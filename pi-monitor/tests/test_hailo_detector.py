"""Tests for the Hailo backend's output decoding (no Hailo chip needed) and backend choice."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))
sys.path.insert(0, str(PROJECT_ROOT / "yolov5"))

import crossing_monitor as cm  # noqa: E402
import hailo_detector as hd  # noqa: E402
from settings import load_settings  # noqa: E402
from utils.augmentations import letterbox  # noqa: E402

NAMES = ["human", "deer", "fox", "vehicle"]


def row(x1, y1, x2, y2, score, size=640):
    """A chip output row for a box given in letterboxed-image pixels."""
    return [y1 / size, x1 / size, y2 / size, x2 / size, score]


class GeometryTests(unittest.TestCase):
    def test_matches_yolov5_letterbox_padding(self):
        for shape in [(720, 1280, 3), (1080, 1920, 3), (480, 640, 3), (640, 360, 3)]:
            frame = np.zeros(shape, np.uint8)
            _, (gain_w, _), (pad_x, pad_y) = letterbox(frame, 640, stride=32, auto=False)
            gain, my_x, my_y = hd.letterbox_geometry(shape)
            self.assertAlmostEqual(gain, gain_w)
            self.assertAlmostEqual(my_x, pad_x)
            self.assertAlmostEqual(my_y, pad_y)


class DecodeTests(unittest.TestCase):
    def test_box_maps_back_to_frame_pixels(self):
        # 1280x720 -> gain 0.5, 640x360 image with 140 px grey bars top and bottom.
        per_class = [[], [row(100, 190, 300, 290, 0.9)], [], []]
        (box, label, score), = hd.decode_detections(per_class, NAMES, ["deer"], 0.25, (720, 1280, 3))
        self.assertEqual(box, (200, 100, 600, 300))
        self.assertEqual(label, "deer")
        self.assertAlmostEqual(score, 0.9)

    def test_filters_classes_and_confidence_and_sorts(self):
        per_class = [
            [row(0, 140, 50, 200, 0.95)],                                   # human: not kept here
            [row(10, 150, 60, 200, 0.3), row(100, 150, 200, 250, 0.2)],     # deer: 0.2 below threshold
            np.array([row(300, 200, 400, 300, 0.8)], np.float32),           # fox
            np.zeros((0, 5), np.float32),
        ]
        found = hd.decode_detections(per_class, NAMES, ["Deer", "fox"], 0.25, (720, 1280, 3))
        self.assertEqual([(label, round(score, 2)) for _, label, score in found], [("fox", 0.8), ("deer", 0.3)])

    def test_boxes_in_padding_are_clipped_to_the_frame(self):
        per_class = [[], [row(-10, 100, 700, 600, 0.5)], [], []]
        (box, _, _), = hd.decode_detections(per_class, NAMES, ["deer"], 0.25, (720, 1280, 3))
        self.assertEqual(box, (0, 0, 1280, 720))

    def test_ignores_class_numbers_without_a_name(self):
        per_class = [[], [], [], [], [row(0, 140, 50, 200, 0.9)]]
        self.assertEqual(hd.decode_detections(per_class, NAMES, NAMES, 0.25, (720, 1280, 3)), [])


class BackendChoiceTests(unittest.TestCase):
    def setUp(self):
        self.settings = load_settings(PROJECT_ROOT / "config" / "simulated_wildlife_road3.json")

    def test_unknown_backend_is_rejected(self):
        with self.assertRaises(ValueError):
            cm.build_detector(self.settings, "", "tpu")

    def test_hailo_backend_gets_species_and_privacy_classes(self):
        with mock.patch.object(hd, "HailoDetector") as fake:
            detect, device = cm.build_detector(self.settings, "", "hailo")
        self.assertIs(detect, fake.return_value)
        self.assertIn("Hailo", device)
        classes, confidence = fake.call_args.args
        self.assertEqual(classes, cm.detection_classes(self.settings))
        self.assertIn("deer", classes)
        self.assertIn("human", classes)
        self.assertEqual(confidence, self.settings.detection.confidence)

    def test_other_errors_are_not_hidden_by_the_fallback(self):
        with mock.patch.object(hd, "HailoDetector", side_effect=KeyError("bug")):
            with self.assertRaises(KeyError):
                cm.build_detector(self.settings, "", "hailo")


@unittest.skipUnless(os.environ.get("CHECK_HAILO") == "1", "set CHECK_HAILO=1 on the Pi to run on the AI HAT+")
class RealChipTests(unittest.TestCase):
    def test_finds_the_deer(self):
        import cv2

        capture = cv2.VideoCapture(str(PROJECT_ROOT / "videos" / "input" / "stable_camera_deer_crossing_road.mp4"))
        capture.set(cv2.CAP_PROP_POS_FRAMES, 150)
        ok, frame = capture.read()
        capture.release()
        self.assertTrue(ok)
        with hd.HailoDetector(["deer"], 0.25) as detect:
            found = detect(frame)
            self.assertEqual(detect.model_name, "NanoDetector_YOLOv5m_v1.hef")
        self.assertEqual([label for _, label, _ in found], ["deer"])


if __name__ == "__main__":
    unittest.main()
