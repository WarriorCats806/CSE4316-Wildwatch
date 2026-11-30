"""Tests for src/settings.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from settings import CONFIG_DIR, DEFAULT_CONFIG, MODEL_CLASSES, SettingsError, load_settings  # noqa: E402

ROAD3_CONFIG = CONFIG_DIR / "simulated_wildlife_road3.json"
VALID_ZONES = {
    "road": [[0.0, 0.5], [1.0, 0.5], [1.0, 1.0], [0.0, 1.0]],
    "warning_zone": [[0.0, 0.4], [1.0, 0.4], [1.0, 1.0], [0.0, 1.0]],
}


class SettingsTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write(self, name, data):
        path = self.tmp / name
        path.write_text(data if isinstance(data, str) else json.dumps(data), encoding="utf-8")
        return path

    def load_override(self, override):
        """Load the real default.json with a temporary per-video override."""
        return load_settings(self.write("video.json", override))

    def assertRejected(self, override, message):
        with self.assertRaises(SettingsError) as caught:
            self.load_override(override)
        self.assertIn(message, str(caught.exception))


# PRD FR-2: North Texas focus, all existing NanoDetector classes (approved 2026-11-17).
NORTH_TEXAS_TARGETS = ("deer", "unknown cervid", "coyote", "fox", "unknown canid", "bobcat", "mountain lion", "unknown cat", "rabbit", "lagomorph", "domestic dog", "turkey")


class ProjectConfigTests(SettingsTestCase):
    def test_road3_config_loads(self):
        settings = load_settings(ROAD3_CONFIG)
        self.assertEqual(settings.target_classes, NORTH_TEXAS_TARGETS)
        self.assertEqual(settings.location_label, "Simulated wildlife road 3 (recorded video)")
        self.assertEqual(settings.detection.confidence, 0.25)
        self.assertEqual(settings.detection.iou, 0.45)
        self.assertEqual(settings.detection.image_size, 640)
        self.assertEqual(settings.tracker.max_missed_frames, 15)
        self.assertTrue(settings.tracker.class_aware)
        self.assertEqual(len(settings.road), 4)
        self.assertEqual(len(settings.warning_zone), 4)
        self.assertEqual(settings.sources, (DEFAULT_CONFIG, ROAD3_CONFIG))

    def test_every_video_config_loads(self):
        video_configs = sorted(p for p in CONFIG_DIR.glob("*.json") if p != DEFAULT_CONFIG)
        self.assertGreaterEqual(len(video_configs), 1)
        for path in video_configs:
            with self.subTest(config=path.name):
                settings = load_settings(path)
                self.assertEqual(settings.target_classes, NORTH_TEXAS_TARGETS)
                self.assertGreaterEqual(len(settings.warning_zone), 3)

    def test_people_and_vehicles_are_never_targets(self):
        self.assertFalse({"human", "vehicle"} & set(load_settings(ROAD3_CONFIG).target_classes))

    def test_default_alone_has_no_zones(self):
        with self.assertRaises(SettingsError) as caught:
            load_settings()
        self.assertIn("zones", str(caught.exception))

    def test_target_classes_match_model_ids(self):
        self.assertEqual(len(MODEL_CLASSES), 25)
        self.assertEqual(MODEL_CLASSES.index("fox"), 2)
        self.assertEqual(MODEL_CLASSES.index("deer"), 5)
        self.assertEqual(MODEL_CLASSES.index("domestic dog"), 7)

    @unittest.skipUnless(os.environ.get("CHECK_MODEL") == "1", "set CHECK_MODEL=1 to compare with the weights file")
    def test_class_list_matches_weights(self):
        import torch

        sys.path.insert(0, str(PROJECT_ROOT / "yolov5"))
        checkpoint = torch.load(PROJECT_ROOT / "models" / "NanoDetector_YOLOv5m_v1.pt", map_location="cpu", weights_only=False)
        names = (checkpoint.get("ema") or checkpoint["model"]).names
        names = [names[i] for i in sorted(names)] if isinstance(names, dict) else list(names)
        self.assertEqual(tuple(names), MODEL_CLASSES)


class MergeTests(SettingsTestCase):
    def test_override_keeps_other_defaults(self):
        settings = self.load_override({"zones": VALID_ZONES, "detection": {"confidence": 0.4}})
        self.assertEqual(settings.detection.confidence, 0.4)
        self.assertEqual(settings.detection.iou, 0.45)
        self.assertEqual(settings.detection.image_size, 640)

    def test_override_replaces_target_list(self):
        settings = self.load_override({"zones": VALID_ZONES, "target_classes": ["deer"]})
        self.assertEqual(settings.target_classes, ("deer",))


class ValidationTests(SettingsTestCase):
    def test_unknown_class_rejected(self):
        self.assertRejected({"zones": VALID_ZONES, "target_classes": ["deer", "dear"]}, "'dear'")

    def test_empty_and_duplicate_classes_rejected(self):
        self.assertRejected({"zones": VALID_ZONES, "target_classes": []}, "non-empty list")
        self.assertRejected({"zones": VALID_ZONES, "target_classes": ["deer", "deer"]}, "duplicates")

    def test_unknown_keys_rejected(self):
        self.assertRejected({"zones": VALID_ZONES, "class_map": {"elk": "deer"}}, "unknown setting 'class_map'")
        self.assertRejected({"zones": VALID_ZONES, "detection": {"confidance": 0.3}}, "detection.confidance")

    def test_out_of_range_numbers_rejected(self):
        self.assertRejected({"zones": VALID_ZONES, "detection": {"confidence": 1.5}}, "detection.confidence")
        self.assertRejected({"zones": VALID_ZONES, "warning": {"cooldown_seconds": -1}}, "warning.cooldown_seconds")

    def test_wrong_types_rejected(self):
        self.assertRejected({"zones": VALID_ZONES, "tracker": {"max_missed_frames": 2.5}}, "whole number")
        self.assertRejected({"zones": VALID_ZONES, "tracker": {"min_hits": True}}, "whole number")
        self.assertRejected({"zones": VALID_ZONES, "tracker": {"class_aware": "yes"}}, "true or false")
        self.assertRejected({"zones": VALID_ZONES, "detection": {"confidence": "0.3"}}, "must be a number")

    def test_missing_required_setting_rejected(self):
        default = json.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
        del default["detection"]["confidence"]
        default_path = self.write("default.json", default)
        with self.assertRaises(SettingsError) as caught:
            load_settings(self.write("video.json", {"zones": VALID_ZONES}), default_path=default_path)
        self.assertIn("missing required setting 'detection.confidence'", str(caught.exception))

    def test_missing_zone_rejected(self):
        self.assertRejected({"zones": {"road": VALID_ZONES["road"]}}, "zones.warning_zone")

    def test_bad_polygons_rejected(self):
        road = VALID_ZONES["road"]
        cases = {
            "outside the 0-1": [[0.0, 0.5], [1.2, 0.5], [1.0, 1.0]],
            "at least 3": [[0.0, 0.5], [1.0, 0.5]],
            "no area": [[0.0, 0.0], [0.5, 0.5], [1.0, 1.0]],
            "invalid point": [[0.0, 0.5], [1.0], [1.0, 1.0]],
        }
        for message, polygon in cases.items():
            with self.subTest(message):
                self.assertRejected({"zones": {"road": road, "warning_zone": polygon}}, message)

    def test_file_errors_are_reported(self):
        with self.assertRaises(SettingsError) as caught:
            load_settings(self.tmp / "missing.json")
        self.assertIn("not found", str(caught.exception))
        with self.assertRaises(SettingsError) as caught:
            load_settings(self.write("broken.json", "{not json"))
        self.assertIn("invalid JSON", str(caught.exception))
        with self.assertRaises(SettingsError) as caught:
            load_settings(self.write("list.json", "[]"))
        self.assertIn("JSON object", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
