"""Zone geometry for the wildlife-crossing monitor.

Polygons are lists of normalized (x, y) points: fractions of frame width and height with
the origin at the top-left, as stored in config/*.json. An animal's position is the
bottom-centre of its bounding box, roughly where it touches the ground (``box_in_zone``,
used for crossings). Warnings use the whole box (``box_overlaps_zone``), so a warning starts
as soon as any part of the animal reaches the zone and lasts until all of it has left, even
where a zone edge runs diagonally. Containment is
tested in normalized space, so a zone gives the same answer at any frame resolution.

This module depends only on the standard library: it knows nothing about the detector,
the tracker, or OpenCV.
"""

from __future__ import annotations

from collections.abc import Sequence

Point = tuple[float, float]
Box = tuple[float, float, float, float]  # x1, y1, x2, y2 in pixels

# Points closer than this to an edge (in normalized units) count as on the boundary.
BOUNDARY_TOLERANCE = 1e-9


def bottom_centre(box: Box) -> Point:
    """Return the pixel point at the middle of a box's bottom edge."""
    x1, _, x2, y2 = box
    return ((x1 + x2) / 2.0, float(y2))


def normalize_point(point: Point, width: int, height: int) -> Point:
    """Convert a pixel point to fractions of the frame size."""
    _check_frame_size(width, height)
    return (point[0] / width, point[1] / height)


def polygon_to_pixels(polygon: Sequence[Point], width: int, height: int) -> list[tuple[int, int]]:
    """Scale a normalized polygon to integer pixel coordinates for drawing."""
    _check_frame_size(width, height)
    return [(round(x * width), round(y * height)) for x, y in polygon]


def point_in_polygon(point: Point, polygon: Sequence[Point]) -> bool:
    """Return True if a normalized point is inside the polygon or on its boundary."""
    px, py = point
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, list(polygon[1:]) + [polygon[0]]):
        if _on_segment(px, py, x1, y1, x2, y2):
            return True
        if (y1 > py) != (y2 > py):
            crossing_x = x1 + (py - y1) * (x2 - x1) / (y2 - y1)
            if px < crossing_x:
                inside = not inside
    return inside


def box_in_zone(box: Box, polygon: Sequence[Point], width: int, height: int) -> bool:
    """Return True if the bottom-centre of a pixel box lies in the zone (boundary included)."""
    return point_in_polygon(normalize_point(bottom_centre(box), width, height), polygon)


def box_overlaps_zone(box: Box, polygon: Sequence[Point], width: int, height: int) -> bool:
    """Return True if any part of a pixel box overlaps the zone (touching the boundary counts).

    Used for warnings: the box turns red as soon as any part of the animal (nose, legs, body)
    reaches the zone and stays red until the whole box has left it, whichever way the zone
    edge slopes.
    """
    x1, y1, x2, y2 = box
    left, right = sorted((x1, x2))
    top, bottom = sorted((y1, y2))
    corners = [normalize_point(p, width, height) for p in ((left, top), (right, top), (right, bottom), (left, bottom))]
    if any(point_in_polygon(corner, polygon) for corner in corners):
        return True  # a box corner is in the zone
    nx1, ny1 = corners[0]
    nx2, ny2 = corners[2]
    if any(nx1 <= x <= nx2 and ny1 <= y <= ny2 for x, y in polygon):
        return True  # a zone corner is in the box
    box_edges = list(zip(corners, corners[1:] + corners[:1]))
    zone_edges = list(zip(polygon, list(polygon[1:]) + [polygon[0]]))
    return any(_segments_cross(p, q, a, b) for p, q in box_edges for a, b in zone_edges)


def _segments_cross(p1: Point, p2: Point, q1: Point, q2: Point) -> bool:
    """True if segments p1-p2 and q1-q2 intersect (touching counts)."""
    def side(a: Point, b: Point, c: Point) -> float:
        return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])

    d1, d2 = side(q1, q2, p1), side(q1, q2, p2)
    d3, d4 = side(p1, p2, q1), side(p1, p2, q2)
    if ((d1 > 0) != (d2 > 0)) and ((d3 > 0) != (d4 > 0)) and 0 not in (d1, d2, d3, d4):
        return True
    return (_on_segment(*p1, *q1, *q2) or _on_segment(*p2, *q1, *q2)
            or _on_segment(*q1, *p1, *p2) or _on_segment(*q2, *p1, *p2))


def _on_segment(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> bool:
    cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)
    if abs(cross) > BOUNDARY_TOLERANCE:
        return False
    return (
        min(x1, x2) - BOUNDARY_TOLERANCE <= px <= max(x1, x2) + BOUNDARY_TOLERANCE
        and min(y1, y2) - BOUNDARY_TOLERANCE <= py <= max(y1, y2) + BOUNDARY_TOLERANCE
    )


def _check_frame_size(width: int, height: int) -> None:
    if width <= 0 or height <= 0:
        raise ValueError(f"Frame size must be positive, got {width}x{height}")
