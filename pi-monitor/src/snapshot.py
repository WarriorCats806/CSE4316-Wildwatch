"""Privacy-safe snapshot of a crossing animal for the dashboard (PRD FR-13).

The snapshot is a crop around the animal, not the whole frame: the animal's box plus a
margin on each side (at least ``MIN_CROP`` pixels square where the frame allows). Any person
or vehicle box that overlaps the crop is blurred beyond recognition before anything else, the
animal's box is outlined, and the result is shrunk to at most ``MAX_SIDE`` pixels and encoded
as JPEG (typically 15-40 KB).

The caller must pass the frame *before* the on-screen overlay is drawn on it. The frame
itself is never modified.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass

import cv2
import numpy as np

MARGIN = 0.6  # extra context on each side, as a fraction of the box's larger side
MIN_CROP = 200  # pixels: small or distant animals still get some surroundings
MAX_SIDE = 480  # pixels: longest side of the saved image
JPEG_QUALITY = 80
BOX_COLOUR = (60, 200, 60)  # BGR green, like the dashboard's accent

Box = Sequence[float]


@dataclass(frozen=True)
class Snapshot:
    jpeg: bytes
    width: int
    height: int
    blurred_regions: int  # people/vehicles blurred inside the crop


def crop_region(box: Box, frame_width: int, frame_height: int) -> tuple[int, int, int, int]:
    """Pixel rectangle (x1, y1, x2, y2) of the snapshot, clamped to the frame."""
    x1, y1, x2, y2 = (float(v) for v in box)
    width, height = max(x2 - x1, 1.0), max(y2 - y1, 1.0)
    # The margin follows the animal's larger side in both directions, so a tall, narrow box
    # (a deer seen side-on) still gets surroundings left and right instead of a thin strip.
    pad = MARGIN * max(width, height)
    half_w = max(width / 2 + pad, MIN_CROP / 2)
    half_h = max(height / 2 + pad, MIN_CROP / 2)
    cx, cy = (x1 + x2) / 2, (y1 + y2) / 2
    left, right = cx - half_w, cx + half_w
    top, bottom = cy - half_h, cy + half_h
    # Shift a crop that runs off one edge back inside rather than cutting it short.
    if left < 0:
        right, left = right - left, 0
    if right > frame_width:
        left, right = left - (right - frame_width), frame_width
    if top < 0:
        bottom, top = bottom - top, 0
    if bottom > frame_height:
        top, bottom = top - (bottom - frame_height), frame_height
    left, top = max(0, int(round(left))), max(0, int(round(top)))
    right, bottom = min(frame_width, int(round(right))), min(frame_height, int(round(bottom)))
    if right - left < 2 or bottom - top < 2:
        raise ValueError(f"box {tuple(box)} is outside the {frame_width}x{frame_height} frame")
    return left, top, right, bottom


def _blur(region: np.ndarray) -> None:
    """Make a region unrecognisable: coarse pixelation, then a blur to soften the blocks."""
    height, width = region.shape[:2]
    if height < 2 or width < 2:
        region[:] = region.mean(axis=(0, 1))
        return
    small = cv2.resize(region, (max(1, width // 16), max(1, height // 16)), interpolation=cv2.INTER_AREA)
    blocky = cv2.resize(small, (width, height), interpolation=cv2.INTER_NEAREST)
    kernel = max(3, (min(width, height) // 4) | 1)
    region[:] = cv2.GaussianBlur(blocky, (kernel, kernel), 0)


def make_snapshot(frame: np.ndarray, box: Box, privacy_boxes: Iterable[Box] = ()) -> Snapshot:
    """Crop around ``box``, blur ``privacy_boxes`` (people, vehicles) and encode as JPEG."""
    frame_height, frame_width = frame.shape[:2]
    left, top, right, bottom = crop_region(box, frame_width, frame_height)
    crop = frame[top:bottom, left:right].copy()

    blurred = 0
    for px1, py1, px2, py2 in privacy_boxes:
        bx1, by1 = max(int(px1) - left, 0), max(int(py1) - top, 0)
        bx2, by2 = min(int(np.ceil(px2)) - left, crop.shape[1]), min(int(np.ceil(py2)) - top, crop.shape[0])
        if bx2 > bx1 and by2 > by1:
            _blur(crop[by1:by2, bx1:bx2])
            blurred += 1

    ax1, ay1, ax2, ay2 = (int(round(v)) for v in box)
    thickness = max(2, round(max(crop.shape[:2]) / 240))
    cv2.rectangle(crop, (ax1 - left, ay1 - top), (ax2 - left, ay2 - top), BOX_COLOUR, thickness, cv2.LINE_AA)

    scale = min(1.0, MAX_SIDE / max(crop.shape[:2]))
    if scale < 1.0:
        crop = cv2.resize(crop, (max(1, round(crop.shape[1] * scale)), max(1, round(crop.shape[0] * scale))),
                          interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", crop, [cv2.IMWRITE_JPEG_QUALITY, JPEG_QUALITY])
    if not ok:
        raise RuntimeError("could not encode the snapshot as JPEG")
    return Snapshot(encoded.tobytes(), crop.shape[1], crop.shape[0], blurred)
