"""Crossing counter for the wildlife-crossing monitor (PRD FR-7).

A **crossing** is a confirmed track whose anchor point (the bottom-centre of its box, the
same point used for the warning zone) is inside the road polygon. Each track is counted at
most once, however long it stays on the road or how often it leaves and comes back, and a
herd of N animals is N tracks, so N crossings.

Each frame, the caller passes the road membership of every visible confirmed track
(``{track_id: on_road}``). A crossing's ``reason`` is ``entered_road`` when the track was
seen off the road first, or ``first_seen_on_road`` when it was already on the road the first
time it was reported (for example, it reached the road before the tracker confirmed it).

This module only counts. It does not import the detector, tracker, zones, or OpenCV.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

CROSSING_REASONS = ("entered_road", "first_seen_on_road")


@dataclass(frozen=True)
class CrossingEvent:
    track_id: int
    frame_index: int
    timestamp: float
    reason: str  # one of CROSSING_REASONS


class CrossingCounter:
    def __init__(self) -> None:
        self._on_road: dict[int, bool] = {}  # last known state of tracks not yet counted
        self._counted: set[int] = set()
        self.total = 0

    def update(self, road_membership: Mapping[int, bool], frame_index: int, timestamp: float) -> list[CrossingEvent]:
        """Process one frame and return the tracks that crossed in it (sorted by track ID)."""
        events: list[CrossingEvent] = []
        for track_id in sorted(road_membership):
            on_road = road_membership[track_id]
            if not isinstance(on_road, bool):
                raise TypeError(f"road membership for track {track_id} must be True or False")
            if track_id in self._counted:
                continue
            previous = self._on_road.get(track_id)
            self._on_road[track_id] = on_road
            if on_road:
                self._counted.add(track_id)
                self._on_road.pop(track_id, None)
                self.total += 1
                reason = "first_seen_on_road" if previous is None else "entered_road"
                events.append(CrossingEvent(track_id, frame_index, timestamp, reason))
        return events

    def has_crossed(self, track_id: int) -> bool:
        return track_id in self._counted

    def forget(self, track_ids: Iterable[int]) -> None:
        """Drop state for tracks that have ended (track IDs are never reused in a run)."""
        for track_id in track_ids:
            self._on_road.pop(track_id, None)
            self._counted.discard(track_id)
