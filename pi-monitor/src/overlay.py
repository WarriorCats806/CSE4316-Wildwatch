"""On-screen overlay drawing for the wildlife-crossing monitor.

Draws, in this order so animals stay visible:
1. the road and warning zones as light, semi-transparent tints with solid outlines;
2. one box per visible confirmed track, labelled ``#<id> <class> <confidence>``, with a dot
   at the bottom-centre point that the zone test uses (red if inside the warning zone);
3. a red banner while the warning engine reports an active warning;
4. a status panel with processing FPS, the source video FPS, and the video position.

Wording is deliberately literal: the banner says an animal *is in* the warning zone, and
the status panel shows processing speed next to the source frame rate. Nothing here
claims prediction or real-time operation.

All functions draw onto the given BGR frame in place and return it. Zone pixels come
from ``zones.polygon_to_pixels`` and anchor points from ``zones.bottom_centre``; this module
does not decide zone membership, tracking, or warnings, it only shows what it is given.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence

import cv2
import numpy as np

from zones import bottom_centre, polygon_to_pixels

# BGR colours
ROAD_COLOUR = (200, 140, 40)  # steel blue
WARNING_ZONE_COLOUR = (0, 165, 255)  # orange
TRACK_COLOUR = (60, 200, 60)  # green: outside the warning zone
TRACK_IN_ZONE_COLOUR = (40, 40, 230)  # red: inside the warning zone
BANNER_COLOUR = (0, 0, 200)
TEXT_COLOUR = (255, 255, 255)
PANEL_COLOUR = (30, 30, 30)

ROAD_ALPHA = 0.18
WARNING_ZONE_ALPHA = 0.22
PANEL_ALPHA = 0.6
FONT = cv2.FONT_HERSHEY_SIMPLEX
ZONE_LABEL_SCALE = 0.65  # relative to ui_scale
STATUS_SCALE = 0.6


def ui_scale(frame: np.ndarray) -> float:
    """Text scale that stays readable from small portrait to large landscape frames."""
    height, width = frame.shape[:2]
    return max(0.35, min(1.2, min(width, height) / 750))


def track_label(track_id: int, class_name: str, confidence: float) -> str:
    return f"#{track_id} {class_name} {confidence:.2f}"


def banner_text(tracks_inside: Sequence[int]) -> str:
    """Banner wording: animals currently inside, or the hold period after they left."""
    if tracks_inside:
        ids = ", ".join(f"#{track_id}" for track_id in tracks_inside)
        return f"WARNING: WILDLIFE IN WARNING ZONE ({ids})"
    return "WARNING: WILDLIFE RECENTLY IN WARNING ZONE"


def status_text(processing_fps: float | None, source_fps: float | None, frame_index: int, video_time: float,
                live: bool = False) -> list[str]:
    """Status panel lines. Processing speed is shown next to the video's own frame rate.

    For a live camera ``video_time`` is seconds since the run started and no source rate is shown.
    """
    speed = "Processing: --" if processing_fps is None else f"Processing: {processing_fps:.1f} FPS"
    if live:
        return [speed, f"Running {video_time:7.1f} s  frame {frame_index}", "Camera feed"]
    if source_fps:
        speed += f" (video {source_fps:.0f} FPS)"
    return [speed, f"Video {video_time:6.2f} s  frame {frame_index}", "Recorded video replay"]


def draw_zones(frame: np.ndarray, road: Sequence[Sequence[float]], warning_zone: Sequence[Sequence[float]]) -> np.ndarray:
    """Tint the road and warning zone and outline them; labels sit at each zone's top edge."""
    height, width = frame.shape[:2]
    scale = ui_scale(frame)
    for polygon, colour, alpha, name in (
        (warning_zone, WARNING_ZONE_COLOUR, WARNING_ZONE_ALPHA, "Warning zone"),
        (road, ROAD_COLOUR, ROAD_ALPHA, "Road"),
    ):
        points = np.array(polygon_to_pixels(polygon, width, height), dtype=np.int32)
        _blend_polygon(frame, points, colour, alpha)
        cv2.polylines(frame, [points], isClosed=True, color=colour, thickness=max(1, round(2 * scale)), lineType=cv2.LINE_AA)
        top = points[np.argmin(points[:, 1])]
        label_w, label_h = _text_size(name, ZONE_LABEL_SCALE * scale)
        x = int(np.clip(top[0], 4, max(4, width - 4 - label_w)))
        y = int(np.clip(top[1] - 6, label_h + 4, height - 4))
        _put_text(frame, name, (x, y), ZONE_LABEL_SCALE * scale, colour)
    return frame


def draw_track(
    frame: np.ndarray,
    track_id: int,
    class_name: str,
    confidence: float,
    box: Sequence[float],
    in_warning_zone: bool,
) -> np.ndarray:
    """Draw one track's box, label, and the bottom-centre anchor used for zone checks."""
    height, width = frame.shape[:2]
    scale = ui_scale(frame)
    colour = TRACK_IN_ZONE_COLOUR if in_warning_zone else TRACK_COLOUR
    x1, y1, x2, y2 = (int(round(v)) for v in box)
    cv2.rectangle(frame, (x1, y1), (x2, y2), colour, max(1, round(2 * scale)))

    anchor_x, anchor_y = (int(round(v)) for v in bottom_centre(box))
    cv2.circle(frame, (anchor_x, min(anchor_y, height - 1)), max(2, round(4 * scale)), colour, -1, lineType=cv2.LINE_AA)

    label = track_label(track_id, class_name, confidence)
    text_w, text_h = _text_size(label, 0.55 * scale)
    pad = max(2, round(3 * scale))
    label_h = text_h + 2 * pad
    top = y1 - label_h if y1 - label_h >= 0 else min(y2, height - label_h)  # above the box, else below
    left = int(np.clip(x1, 0, max(0, width - text_w - 2 * pad)))
    cv2.rectangle(frame, (left, top), (left + text_w + 2 * pad, top + label_h), colour, -1)
    _put_text(frame, label, (left + pad, top + pad + text_h), 0.55 * scale, TEXT_COLOUR, outline=False)
    return frame


def draw_warning_banner(frame: np.ndarray, tracks_inside: Sequence[int]) -> np.ndarray:
    """Solid red banner across the top with a warning triangle and the banner text."""
    width = frame.shape[1]
    scale = ui_scale(frame)
    text = banner_text(tracks_inside)
    text_scale = 0.6 * scale
    text_w, text_h = _text_size(text, text_scale)
    banner_h = text_h + max(12, round(20 * scale))
    icon = banner_h - max(6, round(10 * scale))
    available = width - icon - 3 * max(4, round(8 * scale))
    if text_w > available:  # shrink text on narrow frames instead of cutting it off
        text_scale *= available / text_w
        text_w, text_h = _text_size(text, text_scale)
    cv2.rectangle(frame, (0, 0), (width - 1, banner_h), BANNER_COLOUR, -1)

    margin = max(4, round(8 * scale))
    top, bottom = (banner_h - icon) // 2, (banner_h + icon) // 2
    triangle = np.array([[margin + icon // 2, top], [margin, bottom], [margin + icon, bottom]], dtype=np.int32)
    cv2.fillPoly(frame, [triangle], (0, 215, 255))
    _put_text(frame, "!", (margin + icon // 2 - max(1, round(3 * scale)), bottom - max(1, round(2 * scale))),
              0.5 * scale, (0, 0, 0), outline=False)
    _put_text(frame, text, (2 * margin + icon, (banner_h + text_h) // 2), text_scale, TEXT_COLOUR, outline=False)
    return frame


def draw_status(
    frame: np.ndarray,
    processing_fps: float | None,
    source_fps: float | None,
    frame_index: int,
    video_time: float,
    live: bool = False,
) -> np.ndarray:
    """Semi-transparent status panel in the bottom-left corner."""
    height, width = frame.shape[:2]
    scale = ui_scale(frame)
    lines = status_text(processing_fps, source_fps, frame_index, video_time, live)
    text_scale = STATUS_SCALE * scale
    sizes = [_text_size(line, text_scale) for line in lines]
    pad = max(3, round(6 * scale))
    line_h = max(h for _, h in sizes) + pad
    panel_w = min(width, max(w for w, _ in sizes) + 2 * pad)
    panel_h = line_h * len(lines) + pad
    top = max(0, height - panel_h)
    _blend_rect(frame, (0, top), (panel_w, height), PANEL_COLOUR, PANEL_ALPHA)
    for i, line in enumerate(lines):
        _put_text(frame, line, (pad, top + (i + 1) * line_h), text_scale, TEXT_COLOUR, outline=False)
    return frame


def render_frame(
    frame: np.ndarray,
    *,
    road: Sequence[Sequence[float]],
    warning_zone: Sequence[Sequence[float]],
    tracks: Iterable,
    tracks_inside: Sequence[int],
    warning_active: bool,
    processing_fps: float | None,
    source_fps: float | None,
    frame_index: int,
    video_time: float,
    live: bool = False,
) -> np.ndarray:
    """Draw the full overlay.

    ``tracks`` are the tracker's visible tracks (objects with ``track_id``, ``class_name``,
    ``confidence`` and ``box``). ``tracks_inside`` and ``warning_active`` come straight from
    the warning engine's update for this frame.
    """
    inside = set(tracks_inside)
    draw_zones(frame, road, warning_zone)
    for track in tracks:
        draw_track(frame, track.track_id, track.class_name, track.confidence, track.box, track.track_id in inside)
    if warning_active:
        draw_warning_banner(frame, sorted(inside))
    draw_status(frame, processing_fps, source_fps, frame_index, video_time, live)
    return frame


def _blend_polygon(frame: np.ndarray, points: np.ndarray, colour, alpha: float) -> None:
    """Tint the polygon's pixels: ``(1 - alpha) * pixel + alpha * colour``.

    Works only on the polygon's bounding box and uses OpenCV's blend, because NumPy float
    maths over a large zone took ~85 ms per zone on the Raspberry Pi at 1080x1920."""
    height, width = frame.shape[:2]
    x, y, w, h = cv2.boundingRect(points)
    x1, y1, x2, y2 = max(x, 0), max(y, 0), min(x + w, width), min(y + h, height)
    if x2 <= x1 or y2 <= y1:
        return
    roi = frame[y1:y2, x1:x2]
    mask = np.zeros(roi.shape[:2], dtype=np.uint8)
    cv2.fillPoly(mask, [points - np.array([x1, y1], dtype=points.dtype)], 255)
    tinted = cv2.addWeighted(roi, 1 - alpha, np.full_like(roi, colour), alpha, 0)
    cv2.copyTo(tinted, mask, roi)


def _blend_rect(frame: np.ndarray, top_left, bottom_right, colour, alpha: float) -> None:
    (x1, y1), (x2, y2) = top_left, bottom_right
    region = frame[y1:y2, x1:x2]
    region[:] = (region * (1 - alpha) + np.array(colour, dtype=np.float32) * alpha).astype(np.uint8)


def _text_size(text: str, scale: float) -> tuple[int, int]:
    (w, h), _ = cv2.getTextSize(text, FONT, scale, _thickness(scale))
    return w, h


def _thickness(scale: float) -> int:
    return max(1, round(2 * scale))


def _put_text(frame: np.ndarray, text: str, origin, scale: float, colour, outline: bool = True) -> None:
    """Text with an optional dark outline so it reads on light snow and dark road alike."""
    if outline:
        cv2.putText(frame, text, origin, FONT, scale, (0, 0, 0), _thickness(scale) + 2, cv2.LINE_AA)
    cv2.putText(frame, text, origin, FONT, scale, colour, _thickness(scale), cv2.LINE_AA)
