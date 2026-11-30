"""Tests for src/detection_filter.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from detection_filter import containment, remove_nested_duplicates  # noqa: E402

TIGHT = ((100, 100, 200, 220), "deer", 0.80)  # the deer itself
OVERSIZED = ((60, 40, 400, 330), "deer", 0.45)  # deer + feeder around it


class ContainmentTests(unittest.TestCase):
    def test_fully_inside_partly_inside_and_apart(self):
        self.assertEqual(containment(TIGHT[0], OVERSIZED[0]), 1.0)
        self.assertAlmostEqual(containment((0, 0, 100, 100), (50, 0, 150, 100)), 0.5)
        self.assertEqual(containment((0, 0, 10, 10), (20, 20, 30, 30)), 0.0)
        self.assertEqual(containment((5, 5, 5, 9), (0, 0, 10, 10)), 0.0)  # zero-area box


class RemoveNestedDuplicatesTests(unittest.TestCase):
    def test_oversized_second_box_on_one_deer_is_removed(self):
        self.assertEqual(remove_nested_duplicates([OVERSIZED, TIGHT]), [TIGHT])

    def test_default_keeps_the_tight_box_even_when_it_is_weaker(self):
        strong_oversized = (OVERSIZED[0], "deer", 0.90)
        self.assertEqual(remove_nested_duplicates([strong_oversized, TIGHT]), [TIGHT])
        self.assertEqual(remove_nested_duplicates([strong_oversized, TIGHT], drop="lower_confidence"),
                         [strong_oversized])

    def test_different_classes_are_never_merged(self):
        raccoon_under_deer_box = ((150, 250, 220, 320), "rabbit", 0.7)  # a raccoon the model calls rabbit
        kept = remove_nested_duplicates([OVERSIZED, raccoon_under_deer_box])
        self.assertEqual(kept, [OVERSIZED, raccoon_under_deer_box])

    def test_two_deer_side_by_side_are_both_kept(self):
        doe, buck = ((0, 0, 100, 120), "deer", 0.8), ((80, 10, 190, 130), "deer", 0.7)  # overlap, not nested
        self.assertEqual(remove_nested_duplicates([doe, buck]), [doe, buck])

    def test_threshold_controls_how_nested_counts(self):
        half_inside = ((0, 0, 100, 100), "deer", 0.5)
        big = ((50, -50, 400, 300), "deer", 0.9)
        self.assertEqual(len(remove_nested_duplicates([big, half_inside])), 2)
        self.assertEqual(len(remove_nested_duplicates([big, half_inside], containment_threshold=0.5)), 1)

    def test_three_nested_boxes_leave_one(self):
        boxes = [((0, 0, 400, 400), "deer", 0.3), ((50, 50, 300, 300), "deer", 0.9), ((100, 100, 200, 200), "deer", 0.5)]
        self.assertEqual(remove_nested_duplicates(boxes), [boxes[2]])
        self.assertEqual(remove_nested_duplicates(boxes, drop="lower_confidence"), [boxes[1]])

    def test_order_is_kept_and_input_is_not_changed(self):
        other = ((500, 500, 520, 520), "fox", 0.6)
        detections = [other, OVERSIZED, TIGHT]
        self.assertEqual(remove_nested_duplicates(detections), [other, TIGHT])
        self.assertEqual(detections, [other, OVERSIZED, TIGHT])

    def test_empty_and_bad_arguments(self):
        self.assertEqual(remove_nested_duplicates([]), [])
        with self.assertRaises(ValueError):
            remove_nested_duplicates([TIGHT], containment_threshold=0)
        with self.assertRaises(ValueError):
            remove_nested_duplicates([TIGHT], drop="smaller")

    def test_does_not_load_the_model(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import detection_filter; "
                "print(sorted(m for m in ('torch', 'cv2', 'video_detector') if m in sys.modules))")
        result = subprocess.run([sys.executable, "-c", code, str(PROJECT_ROOT / "src")],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
