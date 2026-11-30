"""Tests for src/snapshot.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import sys
import unittest
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import snapshot as sn  # noqa: E402

W, H = 1280, 720


def checkerboard(width=W, height=H, cell=8):
    """High-detail test frame: blurring it destroys the pattern, which is easy to measure."""
    y, x = np.indices((height, width))
    board = (((x // cell) + (y // cell)) % 2 * 255).astype(np.uint8)
    return cv2.merge([board, board, board])


def decode(snap):
    image = cv2.imdecode(np.frombuffer(snap.jpeg, np.uint8), cv2.IMREAD_COLOR)
    assert image is not None, "not a valid JPEG"
    return image


class CropRegionTests(unittest.TestCase):
    def test_crop_adds_context_around_the_animal(self):
        left, top, right, bottom = sn.crop_region((600, 300, 700, 380), W, H)
        self.assertLess(left, 600)
        self.assertGreater(right, 700)
        self.assertLess(top, 300)
        self.assertGreater(bottom, 380)

    def test_tall_narrow_animal_gets_context_on_every_side(self):
        left, top, right, bottom = sn.crop_region((600, 200, 660, 520), W, H)  # 60 x 320 box
        self.assertGreater(right - left, 400)  # not a thin strip around the 60 px wide box
        self.assertLess(left, 600 - 150)

    def test_small_animal_still_gets_a_minimum_crop(self):
        left, top, right, bottom = sn.crop_region((640, 360, 650, 368), W, H)
        self.assertGreaterEqual(right - left, sn.MIN_CROP - 1)
        self.assertGreaterEqual(bottom - top, sn.MIN_CROP - 1)

    def test_crop_at_the_frame_edge_is_shifted_inside_not_cut_short(self):
        left, top, right, bottom = sn.crop_region((0, 0, 60, 50), W, H)
        self.assertEqual((left, top), (0, 0))
        self.assertGreaterEqual(right, sn.MIN_CROP - 1)
        left, top, right, bottom = sn.crop_region((W - 60, H - 50, W, H), W, H)
        self.assertEqual((right, bottom), (W, H))
        self.assertGreaterEqual(right - left, sn.MIN_CROP - 1)

    def test_huge_animal_is_limited_to_the_frame(self):
        self.assertEqual(sn.crop_region((10, 10, W - 10, H - 10), W, H), (0, 0, W, H))

    def test_box_poking_past_the_edge_still_gives_a_crop_inside_the_frame(self):
        """Tracker boxes are predicted from motion and can run slightly off the frame."""
        left, top, right, bottom = sn.crop_region((W - 40, 100, W + 30, 160), W, H)
        self.assertEqual(right, W)
        self.assertGreaterEqual(left, 0)
        self.assertGreater(right - left, 100)


class SnapshotTests(unittest.TestCase):
    def test_jpeg_is_small_and_never_larger_than_max_side(self):
        snap = sn.make_snapshot(checkerboard(), (100, 100, 1100, 650))
        image = decode(snap)
        self.assertEqual((image.shape[1], image.shape[0]), (snap.width, snap.height))
        self.assertLessEqual(max(snap.width, snap.height), sn.MAX_SIDE)
        self.assertLess(len(snap.jpeg), 300_000)  # the database accepts at most ~300 KB

    def test_real_frame_size_is_typical(self):
        frame = cv2.GaussianBlur(np.random.default_rng(1).integers(0, 255, (H, W, 3), np.uint8), (9, 9), 0)
        self.assertLess(len(sn.make_snapshot(frame, (600, 300, 760, 420)).jpeg), 80_000)

    def test_the_frame_is_not_modified(self):
        frame = checkerboard()
        before = frame.copy()
        sn.make_snapshot(frame, (600, 300, 700, 380), privacy_boxes=[(560, 300, 600, 380)])
        self.assertTrue(np.array_equal(frame, before))

    def test_people_and_vehicles_in_the_crop_are_blurred(self):
        frame = checkerboard()
        animal, person = (600, 300, 700, 400), (555, 290, 595, 410)  # person beside the animal, inside the crop
        clean = decode(sn.make_snapshot(frame, animal))
        snap = sn.make_snapshot(frame, animal, privacy_boxes=[person])
        self.assertEqual(snap.blurred_regions, 1)
        blurred = decode(snap)
        left, top, _, _ = sn.crop_region(animal, W, H)
        scale = snap.width / (sn.crop_region(animal, W, H)[2] - left)
        x1, y1 = int((person[0] - left) * scale) + 3, int((person[1] - top) * scale) + 3
        x2, y2 = int((person[2] - left) * scale) - 3, int((person[3] - top) * scale) - 3
        detail_before = clean[y1:y2, x1:x2].std()
        detail_after = blurred[y1:y2, x1:x2].std()
        self.assertGreater(detail_before, 60)  # the checkerboard is clearly visible...
        self.assertLess(detail_after, detail_before / 4)  # ...and gone once blurred

    def test_boxes_outside_the_crop_are_ignored(self):
        snap = sn.make_snapshot(checkerboard(), (600, 300, 700, 380), privacy_boxes=[(0, 0, 40, 40)])
        self.assertEqual(snap.blurred_regions, 0)

    def test_tiny_privacy_box_does_not_crash(self):
        snap = sn.make_snapshot(checkerboard(), (600, 300, 700, 380), privacy_boxes=[(620, 320, 621, 321)])
        self.assertEqual(snap.blurred_regions, 1)

    def test_animal_box_is_outlined(self):
        frame = np.full((H, W, 3), 128, np.uint8)
        image = decode(sn.make_snapshot(frame, (600, 300, 700, 380)))
        green = (image[:, :, 1].astype(int) - image[:, :, 2].astype(int)) > 80
        self.assertGreater(green.sum(), 50)


if __name__ == "__main__":
    unittest.main()
