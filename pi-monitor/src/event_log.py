"""Event logging for the wildlife-crossing monitor.

Each video-processing run writes one JSON Lines file to ``events/``:
``<video stem>_<UTC start time>.jsonl``, for example
``simulated_wildlife_road3_20261109T153012Z.jsonl``. The file is opened in exclusive-create
mode, so an existing file is never overwritten; a name clash adds ``_2``, ``_3``, ...
Nothing in this module deletes or edits earlier files.

Every line is one JSON object with an ``event_type``:

* ``run_started`` / ``run_finished``: run metadata (video, frame size, zones, settings, counts).
* ``track_started``: a track was confirmed and given an ID.
* ``warning_triggered``: a track entered the warning zone (``reason`` is ``entered`` or
  ``first_seen_inside``).
* ``crossing``: a track's anchor entered the road (``reason`` is ``entered_road`` or
  ``first_seen_on_road``); at most once per track. ``warning_lead_s`` is how long before the
  crossing the track's first warning fired (video time), or null if it had no warning.
* ``track_ended``: a track was dropped after too many missed frames, the video ended, or a
  live run was stopped. It summarizes the track and is the natural source for one dashboard
  row per animal.

Every record has a UTC processing timestamp (``recorded_at``) and, except run records,
the video position (``frame_index``, ``video_time_s``). For a live camera run,
``video_time_s`` is seconds since the run started and ``recorded_at`` is the real time of
the event; ``run_started`` records the source under ``source``. Track records also carry the fields
of the dashboard ``detections`` table (dashboard/src/types.ts): ``detected_at``,
``animal_class``, ``confidence``, ``location_label``, ``warning_triggered``,
``warning_triggered_at`` and ``notes``.

This module does not import the detector, tracker, zone, or warning code.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
EVENTS_DIR = PROJECT_ROOT / "events"
SCHEMA_VERSION = 1
WARNING_REASONS = ("entered", "first_seen_inside")
CROSSING_REASONS = ("entered_road", "first_seen_on_road")  # same values as crossings.CROSSING_REASONS
END_REASONS = ("lost", "video_end", "run_stopped")  # run_stopped: a live run was stopped


@dataclass(frozen=True)
class TrackSnapshot:
    """What the log needs to know about a track at the moment of an event."""

    track_id: int
    animal_class: str  # class used by the monitor
    model_class: str  # class name exactly as the model reported it
    confidence: float
    box: Sequence[float]  # x1, y1, x2, y2 in pixels
    in_warning_zone: bool
    in_road: bool


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def format_utc(moment: datetime) -> str:
    """ISO 8601 UTC with milliseconds and a Z suffix, e.g. 2026-11-09T15:30:12.345Z."""
    if moment.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def read_events(path: Path) -> list[dict]:
    """Read every record from a .jsonl event file."""
    with Path(path).open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class EventLog:
    """Writes one run's events to a new .jsonl file. Use as a context manager or call close()."""

    def __init__(
        self,
        video_path: Path | str,
        location_label: str,
        events_dir: Path | str = EVENTS_DIR,
        clock: Callable[[], datetime] = utc_now,
    ) -> None:
        self.video_name = Path(video_path).name
        self.location_label = location_label
        self._clock = clock
        self._track_started_at: dict[int, str] = {}
        self._first_warning_at: dict[int, str] = {}
        self._warning_counts: dict[int, int] = {}
        self.counts = {"track_started": 0, "warning_triggered": 0, "crossing": 0, "track_ended": 0}

        events_dir = Path(events_dir)
        events_dir.mkdir(parents=True, exist_ok=True)
        stamp = format_utc(self._clock()).replace("-", "").replace(":", "")[:15] + "Z"  # 20261109T153012Z
        base = f"{Path(video_path).stem}_{stamp}"
        index = 1
        while True:
            name = base if index == 1 else f"{base}_{index}"
            try:
                self._file = (events_dir / f"{name}.jsonl").open("x", encoding="utf-8", newline="\n")
                break
            except FileExistsError:
                index += 1
        self.path = events_dir / f"{name}.jsonl"
        self.run_id = name

    def __enter__(self) -> "EventLog":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()

    # ---- run records -------------------------------------------------------------

    def run_started(
        self,
        *,
        fps: float,
        frame_size: tuple[int, int],
        frame_count: int | None,
        model: str,
        target_classes: Sequence[str],
        zones: Mapping[str, Sequence[Sequence[float]]],
        settings_files: Sequence[str],
        settings: Mapping | None = None,
        source: Mapping | None = None,
    ) -> dict:
        width, height = frame_size
        return self._write(
            {
                "event_type": "run_started",
                "video": self.video_name,
                "source": dict(source) if source else None,
                "location_label": self.location_label,
                "fps": fps,
                "frame_width": width,
                "frame_height": height,
                "frame_count": frame_count,
                "model": model,
                "target_classes": list(target_classes),
                "zones": {name: [list(point) for point in polygon] for name, polygon in zones.items()},
                "settings_files": list(settings_files),
                "settings": dict(settings) if settings else None,
            }
        )

    def run_finished(self, *, frames_processed: int, stopped_by_user: bool) -> dict:
        return self._write(
            {
                "event_type": "run_finished",
                "video": self.video_name,
                "frames_processed": frames_processed,
                "stopped_by_user": stopped_by_user,
                "event_counts": dict(self.counts),
            }
        )

    # ---- track records -----------------------------------------------------------

    def track_started(self, track: TrackSnapshot, *, frame_index: int, video_time: float, first_seen_frame: int) -> dict:
        record = self._track_record("track_started", track, frame_index, video_time)
        self._track_started_at[track.track_id] = record["recorded_at"]
        record["detected_at"] = record["recorded_at"]
        record["first_seen_frame"] = first_seen_frame
        record["warning_triggered"] = False
        record["warning_triggered_at"] = None
        record["notes"] = f"Track {track.track_id} started at video {video_time:.2f} s (frame {frame_index})"
        return self._write(record)

    def warning_triggered(self, track: TrackSnapshot, *, frame_index: int, video_time: float, reason: str) -> dict:
        if reason not in WARNING_REASONS:
            raise ValueError(f"reason must be one of {WARNING_REASONS}, got {reason!r}")
        record = self._track_record("warning_triggered", track, frame_index, video_time)
        self._first_warning_at.setdefault(track.track_id, record["recorded_at"])
        self._warning_counts[track.track_id] = self._warning_counts.get(track.track_id, 0) + 1
        record["detected_at"] = self._track_started_at.get(track.track_id, record["recorded_at"])
        record["reason"] = reason
        record["warning_triggered"] = True
        record["warning_triggered_at"] = record["recorded_at"]
        record["notes"] = f"Track {track.track_id} {reason.replace('_', ' ')} warning zone at video {video_time:.2f} s"
        return self._write(record)

    def crossing(
        self,
        track: TrackSnapshot,
        *,
        frame_index: int,
        video_time: float,
        reason: str,
        warning_lead_s: float | None,
    ) -> dict:
        if reason not in CROSSING_REASONS:
            raise ValueError(f"reason must be one of {CROSSING_REASONS}, got {reason!r}")
        if warning_lead_s is not None and (not math.isfinite(warning_lead_s) or warning_lead_s < 0):
            raise ValueError(f"warning_lead_s must be a non-negative number or None, got {warning_lead_s!r}")
        record = self._track_record("crossing", track, frame_index, video_time)
        first_warning = self._first_warning_at.get(track.track_id)
        record["detected_at"] = record["recorded_at"]  # when the animal reached the road
        record["reason"] = reason
        record["warning_triggered"] = first_warning is not None
        record["warning_triggered_at"] = first_warning
        record["warning_lead_s"] = None if warning_lead_s is None else round(warning_lead_s, 3)
        warned = (f"warning {warning_lead_s:.2f} s earlier" if warning_lead_s is not None else "no warning before it")
        record["notes"] = (f"Track {track.track_id} ({track.animal_class}) {reason.replace('_', ' ')} "
                           f"at video {video_time:.2f} s; {warned}")
        return self._write(record)

    def track_ended(
        self,
        track: TrackSnapshot,
        *,
        frame_index: int,
        video_time: float,
        first_seen_frame: int,
        first_seen_time: float,
        last_seen_frame: int,
        last_seen_time: float,
        detections: int,
        end_reason: str,
    ) -> dict:
        if end_reason not in END_REASONS:
            raise ValueError(f"end_reason must be one of {END_REASONS}, got {end_reason!r}")
        record = self._track_record("track_ended", track, frame_index, video_time)
        warnings = self._warning_counts.get(track.track_id, 0)
        record.update(
            {
                "detected_at": self._track_started_at.get(track.track_id, record["recorded_at"]),
                "end_reason": end_reason,
                "first_seen_frame": first_seen_frame,
                "first_seen_video_time_s": round(first_seen_time, 3),
                "last_seen_frame": last_seen_frame,
                "last_seen_video_time_s": round(last_seen_time, 3),
                "detections": detections,
                "warning_count": warnings,
                "warning_triggered": warnings > 0,
                "warning_triggered_at": self._first_warning_at.get(track.track_id),
                "notes": (
                    f"Track {track.track_id} seen {first_seen_time:.2f}-{last_seen_time:.2f} s of video, "
                    f"{detections} detections, {warnings} warning(s), ended: {end_reason}"
                ),
            }
        )
        return self._write(record)

    # ---- helpers -----------------------------------------------------------------

    def _track_record(self, event_type: str, track: TrackSnapshot, frame_index: int, video_time: float) -> dict:
        confidence = float(track.confidence)
        if not math.isfinite(confidence) or not 0.0 <= confidence <= 1.0:
            raise ValueError(f"confidence must be between 0 and 1, got {track.confidence!r}")
        if len(track.box) != 4:
            raise ValueError(f"box must have 4 values, got {track.box!r}")
        if frame_index < 0 or video_time < 0:
            raise ValueError("frame_index and video_time must not be negative")
        x1, y1, x2, y2 = (round(float(value)) for value in track.box)
        return {
            "recorded_at": format_utc(self._clock()),
            "event_type": event_type,
            "video": self.video_name,
            "frame_index": frame_index,
            "video_time_s": round(video_time, 3),
            "track_id": track.track_id,
            "animal_class": track.animal_class,
            "model_class": track.model_class,
            "confidence": round(confidence, 3),
            "bbox": {"x1": x1, "y1": y1, "x2": x2, "y2": y2},
            "zone": {"in_warning_zone": bool(track.in_warning_zone), "in_road": bool(track.in_road)},
            "location_label": self.location_label,
        }

    def _write(self, record: dict) -> dict:
        if self._file.closed:
            raise ValueError("event log is closed")
        recorded_at = record.pop("recorded_at", None) or format_utc(self._clock())
        full = {"schema_version": SCHEMA_VERSION, "run_id": self.run_id, "recorded_at": recorded_at}
        full.update(record)
        self._file.write(json.dumps(full, ensure_ascii=False, allow_nan=False) + "\n")
        self._file.flush()
        if full["event_type"] in self.counts:
            self.counts[full["event_type"]] += 1
        return full
