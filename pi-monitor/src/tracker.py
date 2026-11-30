"""IoU-based multi-object tracker for the wildlife-crossing monitor.

Each frame, existing tracks are matched to new detections by bounding-box overlap (IoU)
using SciPy's Hungarian solver. A track's box is first shifted by its recent velocity, so
moving animals still overlap their own track and animals crossing paths keep their IDs.

* A new detection starts a tentative track. It receives an ID only after being matched in
  ``min_hits`` consecutive frames; a tentative track that misses a frame is dropped, so
  one-frame false detections never get an ID.
* A confirmed track survives up to ``max_missed_frames`` frames without a match, then ends.
* With ``class_aware`` on, a track only matches detections of its own class.
* IDs start at 1, increase by one per confirmed track, and are never reused in a run.

Detections are ``(box, class_name, confidence)`` tuples with ``box = (x1, y1, x2, y2)`` in
pixels, the same shape ``src/video_detector.detect_frame`` returns. This module does not
import the detector, zones, or warning logic.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

import numpy as np
from scipy.optimize import linear_sum_assignment

Box = tuple[float, float, float, float]
Detection = tuple[Sequence[float], str, float]


@dataclass(frozen=True)
class Observation:
    """One frame in which a track was matched to a detection."""

    frame_index: int
    timestamp: float
    box: Box
    confidence: float


@dataclass(eq=False)
class Track:
    """State of one tracked animal. ``track_id`` is None until the track is confirmed."""

    class_name: str
    box: Box
    confidence: float
    first_seen_frame: int
    first_seen_time: float
    last_seen_frame: int
    last_seen_time: float
    history: deque[Observation]
    track_id: int | None = None
    hits: int = 1
    velocity: tuple[float, float] = (0.0, 0.0)  # pixels per frame, box centre

    @property
    def confirmed(self) -> bool:
        return self.track_id is not None

    def frames_missed(self, frame_index: int) -> int:
        """Frames since this track was last matched (0 if matched in ``frame_index``)."""
        return frame_index - self.last_seen_frame

    def predicted_box(self, frame_index: int) -> Box:
        """Last box shifted by the track's velocity to ``frame_index``."""
        steps = frame_index - self.last_seen_frame
        dx, dy = self.velocity[0] * steps, self.velocity[1] * steps
        x1, y1, x2, y2 = self.box
        return (x1 + dx, y1 + dy, x2 + dx, y2 + dy)


@dataclass(frozen=True)
class TrackerUpdate:
    """Result of one ``IoUTracker.update`` call. All lists hold confirmed tracks only."""

    visible: list[Track] = field(default_factory=list)  # matched to a detection this frame
    started: list[Track] = field(default_factory=list)  # received an ID this frame
    ended: list[Track] = field(default_factory=list)  # dropped this frame after too many misses


class IoUTracker:
    def __init__(
        self,
        iou_threshold: float = 0.3,
        max_missed_frames: int = 15,
        min_hits: int = 3,
        class_aware: bool = True,
        history_length: int | None = 300,
        velocity_smoothing: float = 0.5,
    ) -> None:
        if not 0.0 <= iou_threshold <= 1.0:
            raise ValueError("iou_threshold must be between 0 and 1")
        if max_missed_frames < 0:
            raise ValueError("max_missed_frames must be at least 0")
        if min_hits < 1:
            raise ValueError("min_hits must be at least 1")
        if history_length is not None and history_length < 1:
            raise ValueError("history_length must be at least 1 or None")
        if not 0.0 <= velocity_smoothing < 1.0:
            raise ValueError("velocity_smoothing must be in [0, 1)")
        self.iou_threshold = iou_threshold
        self.max_missed_frames = max_missed_frames
        self.min_hits = min_hits
        self.class_aware = class_aware
        self.history_length = history_length
        self.velocity_smoothing = velocity_smoothing
        self._tracks: list[Track] = []
        self._next_id = 1
        self._last_frame: int | None = None

    @classmethod
    def from_settings(cls, tracker_settings, **kwargs) -> "IoUTracker":
        """Build from a ``settings.TrackerSettings`` (or any object with the same fields)."""
        return cls(
            iou_threshold=tracker_settings.iou_threshold,
            max_missed_frames=tracker_settings.max_missed_frames,
            min_hits=tracker_settings.min_hits,
            class_aware=tracker_settings.class_aware,
            **kwargs,
        )

    @property
    def active_tracks(self) -> list[Track]:
        """Confirmed tracks still alive, including ones currently missing a detection."""
        return [track for track in self._tracks if track.confirmed]

    def update(self, detections: Iterable[Detection], frame_index: int, timestamp: float) -> TrackerUpdate:
        """Match one frame's detections to tracks. ``frame_index`` must increase every call."""
        if self._last_frame is not None and frame_index <= self._last_frame:
            raise ValueError(f"frame_index must increase (got {frame_index} after {self._last_frame})")
        self._last_frame = frame_index
        detections = [self._clean(detection) for detection in detections]

        matches, unmatched = self._match(detections, frame_index)
        started: list[Track] = []
        for track, (box, class_name, confidence) in matches:
            self._observe(track, box, class_name, confidence, frame_index, timestamp)
            if not track.confirmed and track.hits >= self.min_hits:
                self._confirm(track, started)

        for box, class_name, confidence in unmatched:
            track = Track(
                class_name=class_name,
                box=box,
                confidence=confidence,
                first_seen_frame=frame_index,
                first_seen_time=timestamp,
                last_seen_frame=frame_index,
                last_seen_time=timestamp,
                history=deque([Observation(frame_index, timestamp, box, confidence)], maxlen=self.history_length),
            )
            if self.min_hits <= 1:
                self._confirm(track, started)
            self._tracks.append(track)

        kept: list[Track] = []
        ended: list[Track] = []
        for track in self._tracks:
            missed = track.frames_missed(frame_index)
            if not track.confirmed and missed > 0:
                continue  # tentative track missed a frame: discard without using an ID
            if track.confirmed and missed > self.max_missed_frames:
                ended.append(track)
                continue
            kept.append(track)
        self._tracks = kept

        visible = [track for track in kept if track.confirmed and track.last_seen_frame == frame_index]
        return TrackerUpdate(visible=visible, started=started, ended=ended)

    def finish(self) -> list[Track]:
        """End the run: return all confirmed tracks still alive and clear the tracker.

        The ID counter is kept, so IDs are not reused if the same tracker continues.
        """
        ended = self.active_tracks
        self._tracks = []
        return ended

    def _confirm(self, track: Track, started: list[Track]) -> None:
        track.track_id = self._next_id
        self._next_id += 1
        started.append(track)

    def _match(self, detections: list, frame_index: int) -> tuple[list, list]:
        if not self._tracks or not detections:
            return [], detections
        ious = np.zeros((len(self._tracks), len(detections)))
        for row, track in enumerate(self._tracks):
            predicted = track.predicted_box(frame_index)
            for col, (box, class_name, _) in enumerate(detections):
                if self.class_aware and class_name != track.class_name:
                    continue  # never match across classes; IoU stays 0
                ious[row, col] = iou(predicted, box)
        rows, cols = linear_sum_assignment(1.0 - ious)
        matches, matched_cols = [], set()
        for row, col in zip(rows, cols):
            if ious[row, col] > 0.0 and ious[row, col] >= self.iou_threshold:
                matches.append((self._tracks[row], detections[col]))
                matched_cols.add(col)
        unmatched = [detection for col, detection in enumerate(detections) if col not in matched_cols]
        return matches, unmatched

    def _observe(self, track: Track, box: Box, class_name: str, confidence: float, frame_index: int, timestamp: float) -> None:
        steps = track.frames_missed(frame_index)
        old_cx, old_cy = _centre(track.box)
        new_cx, new_cy = _centre(box)
        step_velocity = ((new_cx - old_cx) / steps, (new_cy - old_cy) / steps)
        if track.hits == 1:
            track.velocity = step_velocity
        else:
            keep = self.velocity_smoothing
            track.velocity = (
                keep * track.velocity[0] + (1 - keep) * step_velocity[0],
                keep * track.velocity[1] + (1 - keep) * step_velocity[1],
            )
        track.box = box
        track.class_name = class_name  # unchanged when class_aware; latest class otherwise
        track.confidence = confidence
        track.last_seen_frame = frame_index
        track.last_seen_time = timestamp
        track.hits += 1
        track.history.append(Observation(frame_index, timestamp, box, confidence))

    @staticmethod
    def _clean(detection: Detection) -> tuple[Box, str, float]:
        box, class_name, confidence = detection
        x1, y1, x2, y2 = (float(value) for value in box)
        if x2 <= x1 or y2 <= y1:
            raise ValueError(f"Invalid box {box!r}: x2 and y2 must be greater than x1 and y1")
        return (x1, y1, x2, y2), str(class_name), float(confidence)


def iou(a: Box, b: Box) -> float:
    """Intersection over union of two (x1, y1, x2, y2) boxes."""
    inter_w = min(a[2], b[2]) - max(a[0], b[0])
    inter_h = min(a[3], b[3]) - max(a[1], b[1])
    if inter_w <= 0 or inter_h <= 0:
        return 0.0
    inter = inter_w * inter_h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union


def _centre(box: Box) -> tuple[float, float]:
    return ((box[0] + box[2]) / 2.0, (box[1] + box[3]) / 2.0)
