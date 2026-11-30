"""Tests for src/zones.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from settings import load_settings  # noqa: E402
from zones import (  # noqa: E402
    bottom_centre,
    box_in_zone,
    box_overlaps_zone,
    normalize_point,
    point_in_polygon,
    polygon_to_pixels,
)

SQUARE = [(0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75)]
# Lower half of the frame below a sloped edge, shaped like the draft road zones.
SLOPED_ROAD = [(0.0, 0.6), (1.0, 0.4), (1.0, 1.0), (0.0, 1.0)]
# U shape: the notch between the two arms (x 0.4-0.6, y 0.2-0.7) is outside.
U_SHAPE = [(0.2, 0.2), (0.4, 0.2), (0.4, 0.7), (0.6, 0.7), (0.6, 0.2), (0.8, 0.2), (0.8, 0.9), (0.2, 0.9)]
# Frame sizes of the project videos plus a plain landscape and a tiny frame.
RESOLUTIONS = [(440, 706), (1310, 738), (948, 448), (1228, 694), (1000, 500), (64, 48)]


def scaled_box(norm_box, width, height):
    """Turn a normalized (x1, y1, x2, y2) box into pixel coordinates for a frame size."""
    x1, y1, x2, y2 = norm_box
    return (x1 * width, y1 * height, x2 * width, y2 * height)


class PointInPolygonTests(unittest.TestCase):
    def test_inside_and_outside_square(self):
        self.assertTrue(point_in_polygon((0.5, 0.5), SQUARE))
        self.assertTrue(point_in_polygon((0.26, 0.74), SQUARE))
        for point in [(0.1, 0.5), (0.9, 0.5), (0.5, 0.1), (0.5, 0.9), (0.0, 0.0), (1.0, 1.0)]:
            with self.subTest(point=point):
                self.assertFalse(point_in_polygon(point, SQUARE))

    def test_boundary_counts_as_inside(self):
        edges_and_corners = [
            (0.5, 0.25), (0.75, 0.5), (0.5, 0.75), (0.25, 0.5),  # edge midpoints
            (0.25, 0.25), (0.75, 0.25), (0.75, 0.75), (0.25, 0.75),  # corners
        ]
        for point in edges_and_corners:
            with self.subTest(point=point):
                self.assertTrue(point_in_polygon(point, SQUARE))

    def test_just_outside_boundary_is_outside(self):
        for point in [(0.5, 0.2499), (0.7501, 0.5), (0.5, 0.7501), (0.2499, 0.5)]:
            with self.subTest(point=point):
                self.assertFalse(point_in_polygon(point, SQUARE))

    def test_sloped_edge(self):
        # The edge runs from y=0.6 at x=0 to y=0.4 at x=1, so it is at y=0.5 in the middle.
        self.assertTrue(point_in_polygon((0.5, 0.5), SLOPED_ROAD))  # on the edge
        self.assertTrue(point_in_polygon((0.5, 0.51), SLOPED_ROAD))
        self.assertFalse(point_in_polygon((0.5, 0.49), SLOPED_ROAD))
        self.assertTrue(point_in_polygon((0.9, 0.45), SLOPED_ROAD))
        self.assertFalse(point_in_polygon((0.1, 0.55), SLOPED_ROAD))

    def test_concave_polygon_notch_is_outside(self):
        self.assertTrue(point_in_polygon((0.3, 0.5), U_SHAPE))  # left arm
        self.assertTrue(point_in_polygon((0.7, 0.5), U_SHAPE))  # right arm
        self.assertTrue(point_in_polygon((0.5, 0.8), U_SHAPE))  # base
        self.assertFalse(point_in_polygon((0.5, 0.5), U_SHAPE))  # notch
        self.assertTrue(point_in_polygon((0.5, 0.7), U_SHAPE))  # bottom edge of the notch

    def test_vertex_on_ray_is_counted_once(self):
        # The horizontal ray from each point passes exactly through the diamond's right vertex.
        diamond = [(0.5, 0.1), (0.9, 0.5), (0.5, 0.9), (0.1, 0.5)]
        self.assertTrue(point_in_polygon((0.3, 0.5), diamond))
        self.assertFalse(point_in_polygon((0.05, 0.5), diamond))


# The temporary Pi camera warning zone (config/picamera.json): its right-hand edge runs
# diagonally from (1, 0.558) down to (0.385, 1).
PI_WARNING = [(0.0, 0.564), (1.0, 0.320), (1.0, 0.558), (0.385, 1.0), (0.0, 1.0)]


class OverlapTests(unittest.TestCase):
    """Warnings (red box) use any overlap between the whole box and the warning zone."""

    def test_deer_entering_from_the_right_is_red_before_its_feet_reach_the_zone(self):
        # Measured from the Pi monitor photo: the body covers the road, the bottom edge is still
        # right of the diagonal edge (x=0.56 at that height), as is the bottom-centre.
        box = scaled_box((0.62, 0.65, 0.76, 0.88), 1280, 720)
        self.assertFalse(box_in_zone(box, PI_WARNING, 1280, 720))
        self.assertTrue(box_overlaps_zone(box, PI_WARNING, 1280, 720))

    def test_deer_leaving_to_the_right_stays_red_until_the_box_is_clear(self):
        # Second photo: deer half off the diagonal edge, box reaching the right-hand frame edge.
        box = scaled_box((0.68, 0.54, 1.0, 0.90), 1280, 720)
        self.assertTrue(box_overlaps_zone(box, PI_WARNING, 1280, 720))
        clear = scaled_box((0.75, 0.80, 0.95, 0.98), 1280, 720)  # edge at x=0.66 at its top
        self.assertFalse(box_overlaps_zone(clear, PI_WARNING, 1280, 720))

    def test_box_containing_the_whole_zone_counts(self):
        self.assertTrue(box_overlaps_zone((100, 50, 900, 450), SQUARE, 1000, 500))

    def test_box_crossing_a_narrow_zone_counts(self):
        # No corner of either shape is inside the other, but the edges cross.
        strip = [(0.48, 0.0), (0.52, 0.0), (0.52, 1.0), (0.48, 1.0)]
        self.assertTrue(box_overlaps_zone(scaled_box((0.3, 0.2, 0.7, 0.5), 1000, 500), strip, 1000, 500))
        self.assertFalse(box_overlaps_zone(scaled_box((0.6, 0.2, 0.9, 0.5), 1000, 500), strip, 1000, 500))

    def test_touching_the_zone_edge_counts(self):
        self.assertTrue(box_overlaps_zone((100, 0, 250, 125), SQUARE, 1000, 500))  # corner on (0.25, 0.25)
        self.assertFalse(box_overlaps_zone((100, 0, 249, 124), SQUARE, 1000, 500))

    def test_agrees_with_the_centre_when_the_whole_box_is_inside_or_outside(self):
        for width, height in RESOLUTIONS:
            with self.subTest(size=(width, height)):
                inside = scaled_box((0.4, 0.3, 0.6, 0.6), width, height)
                outside = scaled_box((0.4, 0.0, 0.6, 0.2), width, height)
                self.assertTrue(box_overlaps_zone(inside, SQUARE, width, height))
                self.assertFalse(box_overlaps_zone(outside, SQUARE, width, height))


class BottomCentreTests(unittest.TestCase):
    def test_bottom_centre(self):
        self.assertEqual(bottom_centre((100, 50, 200, 150)), (150.0, 150.0))
        self.assertEqual(bottom_centre((101, 0, 104, 9)), (102.5, 9.0))

    def test_box_top_overlaps_zone_but_bottom_centre_outside(self):
        # Box reaches up into the square, but its feet are below it.
        box = scaled_box((0.4, 0.6, 0.6, 0.9), 1000, 500)
        self.assertFalse(box_in_zone(box, SQUARE, 1000, 500))

    def test_box_mostly_outside_but_bottom_centre_inside(self):
        # Most of the box is above the sloped road edge, but its bottom-centre is on the road.
        box = scaled_box((0.4, 0.1, 0.6, 0.55), 1000, 500)
        self.assertTrue(box_in_zone(box, SLOPED_ROAD, 1000, 500))

    def test_wide_box_with_corner_inside_but_centre_outside(self):
        # The bottom-left corner is in the square, the bottom-centre is not.
        box = scaled_box((0.3, 0.5, 0.9, 0.7), 1000, 500)
        self.assertFalse(box_in_zone(box, [(0.2, 0.6), (0.45, 0.6), (0.45, 0.8), (0.2, 0.8)], 1000, 500))

    def test_bottom_centre_on_zone_edge_is_inside(self):
        # Bottom edge exactly on the square's top edge (y=0.25), centred horizontally.
        for width, height in [(1000, 500), (440, 706), (948, 448)]:
            with self.subTest(size=(width, height)):
                box = (0.45 * width, 0.0, 0.55 * width, 0.25 * height)
                self.assertTrue(box_in_zone(box, SQUARE, width, height))

    def test_one_pixel_above_edge_is_outside(self):
        width, height = 1000, 500  # square top edge at y = 125 px
        self.assertTrue(box_in_zone((450, 50, 550, 125), SQUARE, width, height))
        self.assertFalse(box_in_zone((450, 50, 550, 124), SQUARE, width, height))

    def test_box_touching_frame_bottom(self):
        # Boxes clipped to the frame can end exactly at y = height (normalized 1.0).
        self.assertTrue(box_in_zone((400, 300, 600, 500), SLOPED_ROAD, 1000, 500))
        self.assertFalse(box_in_zone((400, 300, 600, 500), SQUARE, 1000, 500))


class ResolutionTests(unittest.TestCase):
    CASES = [
        ((0.45, 0.30, 0.55, 0.50), SQUARE, True),  # feet in the middle of the square
        ((0.45, 0.60, 0.55, 0.90), SQUARE, False),  # feet below the square
        ((0.10, 0.40, 0.30, 0.50), SQUARE, False),  # feet left of the square
        ((0.40, 0.10, 0.60, 0.55), SLOPED_ROAD, True),  # feet just past the sloped edge
        ((0.40, 0.10, 0.60, 0.45), SLOPED_ROAD, False),  # feet just before it
        ((0.45, 0.30, 0.55, 0.50), U_SHAPE, False),  # feet in the notch
        ((0.25, 0.30, 0.35, 0.50), U_SHAPE, True),  # feet in the left arm
    ]

    def test_same_answer_at_every_resolution(self):
        for norm_box, polygon, expected in self.CASES:
            for width, height in RESOLUTIONS:
                with self.subTest(box=norm_box, size=(width, height)):
                    box = scaled_box(norm_box, width, height)
                    self.assertEqual(box_in_zone(box, polygon, width, height), expected)

    def test_same_answer_with_whole_pixel_boxes(self):
        # Real detector boxes are rounded to whole pixels.
        for norm_box, polygon, expected in self.CASES:
            for width, height in RESOLUTIONS[:5]:
                with self.subTest(box=norm_box, size=(width, height)):
                    box = tuple(round(v) for v in scaled_box(norm_box, width, height))
                    self.assertEqual(box_in_zone(box, polygon, width, height), expected)

    def test_normalize_point(self):
        self.assertEqual(normalize_point((220, 353), 440, 706), (0.5, 0.5))
        self.assertEqual(normalize_point((1310, 0), 1310, 738), (1.0, 0.0))

    def test_polygon_to_pixels(self):
        self.assertEqual(polygon_to_pixels(SQUARE, 1000, 500), [(250, 125), (750, 125), (750, 375), (250, 375)])
        self.assertEqual(polygon_to_pixels(SLOPED_ROAD, 440, 706), [(0, 424), (440, 282), (440, 706), (0, 706)])

    def test_invalid_frame_size_rejected(self):
        for width, height in [(0, 500), (500, 0), (-1, 10)]:
            with self.subTest(size=(width, height)):
                with self.assertRaises(ValueError):
                    box_in_zone((0, 0, 1, 1), SQUARE, width, height)
                with self.assertRaises(ValueError):
                    polygon_to_pixels(SQUARE, width, height)


class PerVideoConfigTests(unittest.TestCase):
    """Zones come from each video's settings file; the same box can differ between videos."""

    def test_zones_follow_each_video_config(self):
        near_zone = {"road": [list(p) for p in SLOPED_ROAD], "warning_zone": [[0.0, 0.3], [1.0, 0.3], [1.0, 1.0], [0.0, 1.0]]}
        far_zone = {"road": [list(p) for p in SLOPED_ROAD], "warning_zone": [[0.0, 0.8], [1.0, 0.8], [1.0, 1.0], [0.0, 1.0]]}
        with tempfile.TemporaryDirectory() as tmp:
            paths = {}
            for name, zones in {"near": near_zone, "far": far_zone}.items():
                paths[name] = Path(tmp) / f"{name}.json"
                paths[name].write_text(json.dumps({"location_label": name, "zones": zones}), encoding="utf-8")
            near = load_settings(paths["near"])
            far = load_settings(paths["far"])

        box = scaled_box((0.45, 0.2, 0.55, 0.5), 948, 448)  # feet at y = 0.5
        self.assertTrue(box_in_zone(box, near.warning_zone, 948, 448))
        self.assertFalse(box_in_zone(box, far.warning_zone, 948, 448))

    def test_road3_draft_zones_load_as_polygons(self):
        # Only checks that the draft file works with this module. The road3 camera moves,
        # so these polygons are not validated road boundaries and no positions are asserted.
        settings = load_settings(PROJECT_ROOT / "config" / "simulated_wildlife_road3.json")
        self.assertEqual(len(polygon_to_pixels(settings.warning_zone, 440, 706)), 4)
        self.assertIsInstance(box_in_zone((164, 204, 268, 274), settings.warning_zone, 440, 706), bool)


class IndependenceTests(unittest.TestCase):
    def test_zones_module_does_not_load_detector_tracker_or_opencv(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import zones; "
            "print(sorted(m for m in ('torch', 'cv2', 'numpy', 'video_detector', 'tracker', 'models') if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
