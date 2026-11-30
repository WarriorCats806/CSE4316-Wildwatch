"""Remove duplicate boxes on one animal before tracking.

NanoDetector sometimes reports the same animal twice with the same class: a tight box on the
animal and a second, larger box around the animal and its surroundings (for example a deer
and the feeder it eats from). YOLOv5's own duplicate removal (non-maximum suppression) keeps
both because their overlap ratio (IoU) is low: the small box is inside the big one, but the
big one is mostly empty. In the tracker the second box can become a second track, which
would give a second warning and count a second crossing for one animal.

``remove_nested_duplicates`` treats two boxes of the same class as one animal when the
smaller box lies at least ``containment`` (default 0.8) inside the larger one, and keeps one
of them: the smaller box (``drop="larger"``, the default) or the higher-confidence box
(``drop="lower_confidence"``). Boxes of different classes are never merged, so a raccoon under
a deer's box is kept.

The defaults were chosen on 754 Texas trail-camera images (Roboflow "Trailcam Detection" v2,
valid + test): same-class duplicates fell from 13 to 3 and one of 594 found deer was lost;
"lower_confidence" removed the same duplicates but lost three. Two real animals can be nested
(19 labelled pairs there, e.g. a fawn in front of a doe), which is why the rule is strict.

Detections are ``(box, class_name, confidence)`` tuples with ``box = (x1, y1, x2, y2)``, the
same shape ``video_detector.detect_frame`` returns. This module does not import the model.
"""

from __future__ import annotations

from collections.abc import Sequence

DEFAULT_CONTAINMENT = 0.8
DROP_RULES = ("lower_confidence", "larger")

Detection = tuple[Sequence[float], str, float]


def _area(box: Sequence[float]) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def containment(inner: Sequence[float], outer: Sequence[float]) -> float:
    """Share of ``inner``'s area that lies inside ``outer`` (0 to 1)."""
    width = min(inner[2], outer[2]) - max(inner[0], outer[0])
    height = min(inner[3], outer[3]) - max(inner[1], outer[1])
    area = _area(inner)
    return max(0.0, width) * max(0.0, height) / area if area > 0 else 0.0


def remove_nested_duplicates(detections: Sequence[Detection], containment_threshold: float = DEFAULT_CONTAINMENT,
                             drop: str = "larger") -> list[Detection]:
    """Return ``detections`` without same-class boxes nested inside another (order kept)."""
    if not 0.0 < containment_threshold <= 1.0:
        raise ValueError("containment_threshold must be in (0, 1]")
    if drop not in DROP_RULES:
        raise ValueError(f"drop must be one of {DROP_RULES}, got {drop!r}")
    dropped: set[int] = set()
    # Strongest first, so a box removed early can no longer remove others.
    order = sorted(range(len(detections)), key=lambda i: -detections[i][2])
    for a_pos, i in enumerate(order):
        if i in dropped:
            continue
        for j in order[a_pos + 1:]:
            if j in dropped or i in dropped or detections[i][1] != detections[j][1]:
                continue
            box_i, box_j = detections[i][0], detections[j][0]
            small, large = (i, j) if _area(box_i) <= _area(box_j) else (j, i)
            if containment(detections[small][0], detections[large][0]) < containment_threshold:
                continue
            if drop == "larger":
                dropped.add(large)
            else:  # lower confidence; j is never stronger than i in this order
                dropped.add(j)
    return [d for k, d in enumerate(detections) if k not in dropped]
