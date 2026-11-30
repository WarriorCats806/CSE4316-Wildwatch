"""Zone-triggered warning logic for the wildlife-crossing monitor.

Each frame, the caller passes the video frame number, its video timestamp, and the
zone membership of every confirmed track visible in that frame (``{track_id: in_zone}``).
The engine reports two separate things:

* **Warning events**: a track moved from outside to inside the warning zone. A track
  first seen already inside also counts, because the animal is in the zone either way.
  A track staying inside never repeats its event. After a warning, the same track cannot
  trigger another one until ``cooldown_seconds`` of video time have passed.
* **Warning-active state**: true while any visible track is inside the zone, and for
  ``hold_seconds`` of video time after the last frame in which one was. This is what the
  on-screen banner shows; it does not depend on whether an event fired.

A track that is not visible in a frame keeps its last known inside/outside state, so a
brief detection gap does not create a new entry. All timing uses the timestamps passed
in, never the computer clock, so results are the same however fast frames are processed.

This is zone-triggered only: it does not predict where an animal is heading.
It does not import the detector, tracker, zone geometry, or OpenCV.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

# Tolerance when comparing video timestamps (seconds), so frame_index / fps rounding
# cannot shift a cooldown or hold boundary by one frame.
TIME_TOLERANCE = 1e-9


@dataclass(frozen=True)
class WarningEvent:
    """One warning: a track entered the warning zone."""

    track_id: int
    frame_index: int
    timestamp: float
    reason: str  # "entered" (was outside) or "first_seen_inside" (no earlier state)


@dataclass(frozen=True)
class WarningUpdate:
    """Result of one ``WarningEngine.update`` call."""

    events: list[WarningEvent] = field(default_factory=list)  # new warnings this frame
    suppressed: list[int] = field(default_factory=list)  # entries ignored because of cooldown
    exits: list[int] = field(default_factory=list)  # tracks that moved from inside to outside
    tracks_inside: list[int] = field(default_factory=list)  # visible tracks inside this frame
    active: bool = False  # warning banner state (includes the hold time)


class WarningEngine:
    def __init__(self, cooldown_seconds: float = 3.0, hold_seconds: float = 1.0) -> None:
        if cooldown_seconds < 0 or hold_seconds < 0:
            raise ValueError("cooldown_seconds and hold_seconds must be at least 0")
        self.cooldown_seconds = float(cooldown_seconds)
        self.hold_seconds = float(hold_seconds)
        self._inside: dict[int, bool] = {}  # last known zone state per track
        self._last_warning: dict[int, float] = {}  # timestamp of each track's last warning
        self._last_inside_time: float | None = None
        self._last_frame: int | None = None
        self._last_timestamp: float | None = None

    @classmethod
    def from_settings(cls, warning_settings) -> "WarningEngine":
        """Build from a ``settings.WarningSettings`` (or any object with the same fields)."""
        return cls(warning_settings.cooldown_seconds, warning_settings.hold_seconds)

    def update(self, zone_membership: Mapping[int, bool], frame_index: int, timestamp: float) -> WarningUpdate:
        """Process one frame. ``frame_index`` must increase and ``timestamp`` must not decrease."""
        if self._last_frame is not None and frame_index <= self._last_frame:
            raise ValueError(f"frame_index must increase (got {frame_index} after {self._last_frame})")
        if self._last_timestamp is not None and timestamp < self._last_timestamp:
            raise ValueError(f"timestamp must not decrease (got {timestamp} after {self._last_timestamp})")
        self._last_frame = frame_index
        self._last_timestamp = timestamp

        events: list[WarningEvent] = []
        suppressed: list[int] = []
        exits: list[int] = []
        tracks_inside: list[int] = []
        for track_id in sorted(zone_membership):
            in_zone = zone_membership[track_id]
            if not isinstance(in_zone, bool):
                raise TypeError(f"zone membership for track {track_id} must be True or False")
            previous = self._inside.get(track_id)
            self._inside[track_id] = in_zone
            if not in_zone:
                if previous:
                    exits.append(track_id)
                continue

            tracks_inside.append(track_id)
            if previous:
                continue  # still inside: no repeat
            last = self._last_warning.get(track_id)
            if last is not None and timestamp - last < self.cooldown_seconds - TIME_TOLERANCE:
                suppressed.append(track_id)
                continue
            self._last_warning[track_id] = timestamp
            reason = "first_seen_inside" if previous is None else "entered"
            events.append(WarningEvent(track_id, frame_index, timestamp, reason))

        if tracks_inside:
            self._last_inside_time = timestamp
        active = (
            self._last_inside_time is not None
            and timestamp - self._last_inside_time <= self.hold_seconds + TIME_TOLERANCE
        )
        return WarningUpdate(events, suppressed, exits, tracks_inside, active)

    def forget(self, track_ids: Iterable[int]) -> None:
        """Drop stored state for tracks that have ended (track IDs are never reused)."""
        for track_id in track_ids:
            self._inside.pop(track_id, None)
            self._last_warning.pop(track_id, None)

    def is_inside(self, track_id: int) -> bool | None:
        """Last known zone state of a track, or None if it has not been seen."""
        return self._inside.get(track_id)
