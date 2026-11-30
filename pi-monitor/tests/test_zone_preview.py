"""Tests for src/zone_preview.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v

Everything is written to temporary folders; nothing is written to videos/output.
"""

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import zone_preview as zp  # noqa: E402
from settings import SettingsError  # noqa: E402

ZONES = {
    "road": [[0.0, 0.6], [1.0, 0.6], [1.0, 1.0], [0.0, 1.0]],
    "warning_zone": [[0.0, 0.4], [1.0, 0.4], [1.0, 1.0], [0.0, 1.0]],
}


def textured_frame(width=320, height=240, seed=0, shift=0):
    """Random blocky texture (good ORB features), optionally shifted right by ``shift`` px."""
    rng = np.random.default_rng(seed)
    big = cv2.resize(rng.integers(0, 255, (60, 80), dtype=np.uint8), (width + 100, height), interpolation=cv2.INTER_NEAREST)
    gray = big[:, 50 - shift:50 - shift + width]
    return cv2.cvtColor(np.ascontiguousarray(gray), cv2.COLOR_GRAY2BGR)


class TempDirTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def write_config(self, stem, description):
        path = self.dir / f"{stem}.json"
        path.write_text(json.dumps({"description": description, "location_label": stem, "zones": ZONES}), encoding="utf-8")
        return path

    def write_video(self, name="clip.mp4", frames=30, fps=10.0, moving=False):
        path = self.dir / name
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (320, 240))
        for i in range(frames):
            writer.write(textured_frame(shift=(round(i * 1.5) if moving else 0)))
        writer.release()
        return path


class SamplingAndNamingTests(unittest.TestCase):
    def test_sample_frame_indices(self):
        self.assertEqual(zp.sample_frame_indices(223, 6), [0, 44, 89, 133, 178, 222])
        self.assertEqual(zp.sample_frame_indices(10, 1), [0])
        self.assertEqual(zp.sample_frame_indices(3, 6), [0, 1, 2])  # no duplicates
        self.assertEqual(zp.sample_frame_indices(0, 6), [])
        self.assertEqual(zp.sample_frame_indices(100, 0), [])

    def test_samples_include_first_and_last_frame(self):
        for total, count in [(223, 6), (1309, 8), (197, 6), (229, 4)]:
            with self.subTest(total=total, count=count):
                indices = zp.sample_frame_indices(total, count)
                self.assertEqual((indices[0], indices[-1]), (0, total - 1))
                self.assertEqual(len(indices), count)

    def test_preview_filename_has_frame_and_time(self):
        self.assertEqual(zp.preview_filename("simulated_wildlife_road3", 96, 30.0), "simulated_wildlife_road3_f0096_t3.20s.png")
        self.assertEqual(zp.preview_filename("turkey_crossing", 1308, 30.0), "turkey_crossing_f1308_t43.60s.png")


class ZoneConfigTests(TempDirTestCase):
    def test_no_config_means_none(self):
        zones = zp.load_zone_config(Path("videos/input/turkey_crossing.mp4"), self.dir)
        self.assertEqual(zones.status, "NONE")
        self.assertIsNone(zones.road)

    def test_draft_description_marks_draft(self):
        self.write_config("clip", "Draft zones for testing")
        zones = zp.load_zone_config(Path("clip.mp4"), self.dir)
        self.assertEqual(zones.status, "DRAFT")
        self.assertEqual(zones.warning_zone[0], (0.0, 0.4))

    def test_other_description_marks_configured(self):
        self.write_config("clip", "Checked against the road edge")
        self.assertEqual(zp.load_zone_config(Path("clip.mp4"), self.dir).status, "CONFIGURED")

    def test_invalid_config_raises(self):
        (self.dir / "clip.json").write_text(json.dumps({"zones": {"road": [[0, 0], [1, 1]]}}), encoding="utf-8")
        with self.assertRaises(SettingsError):
            zp.load_zone_config(Path("clip.mp4"), self.dir)

    def test_project_road3_config_is_draft(self):
        zones = zp.load_zone_config(PROJECT_ROOT / "videos" / "input" / "simulated_wildlife_road3.mp4")
        self.assertEqual(zones.status, "DRAFT")


class HeaderTests(unittest.TestCase):
    def test_header_for_draft_moving_camera(self):
        zones = zp.ZoneConfig("DRAFT", Path("config/simulated_wildlife_road3.json"), (), ())
        lines, flags = zp.header_lines("simulated_wildlife_road3.mp4", 96, 222, 30.0, zones, 0.12)
        self.assertIn("simulated_wildlife_road3.mp4  frame 96/222  t=3.20 s", lines)
        self.assertIn("Zones: DRAFT (config/simulated_wildlife_road3.json)", lines)
        self.assertIn("DRAFT ZONES - not validated road boundaries", flags)
        self.assertIn("MOTION MEASURED (shift 12%): camera or large object moves; fixed zones may not be valid", flags)

    def test_header_for_no_config_fixed_camera(self):
        lines, flags = zp.header_lines("turkey_crossing.mp4", 0, 1308, 30.0, zp.ZoneConfig("NONE", None), 0.004)
        self.assertIn("Zones: NONE - no config file for this video", lines)
        self.assertIn("Low bg shift 0.4% (auto check; does not prove a fixed camera)", lines)
        self.assertEqual(flags, [])

    def test_low_shift_never_claims_a_fixed_camera(self):
        lines, _ = zp.header_lines("x.mp4", 0, 1, 30.0, zp.ZoneConfig("NONE", None), 0.004)
        for text in lines:
            self.assertNotIn("looks fixed", text.lower())
            self.assertNotIn("is fixed", text.lower())

    def test_unmeasured_camera_is_flagged(self):
        _, flags = zp.header_lines("x.mp4", 0, 1, 30.0, zp.ZoneConfig("NONE", None), None)
        self.assertIn("Camera motion: could not be measured", flags)

    def test_no_prediction_or_detection_claims(self):
        zones = zp.ZoneConfig("DRAFT", Path("config/x.json"), (), ())
        lines, flags = zp.header_lines("x.mp4", 0, 1, 30.0, zones, 0.2)
        for text in lines + flags:
            for word in ("predict", "real-time", "warning triggered", "detected"):
                self.assertNotIn(word, text.lower())


class CameraMotionTests(unittest.TestCase):
    def test_identical_frames_have_no_shift(self):
        frame = textured_frame()
        self.assertAlmostEqual(zp.estimate_camera_shift(frame, frame), 0.0)

    def test_shifted_frames_measure_the_shift(self):
        shift = zp.estimate_camera_shift(textured_frame(), textured_frame(shift=40))
        self.assertAlmostEqual(shift, 40 / np.hypot(320, 240), delta=0.01)
        self.assertGreater(shift, zp.MOVING_CAMERA_THRESHOLD)

    def test_featureless_frames_cannot_be_measured(self):
        blank = np.full((240, 320, 3), 128, np.uint8)
        self.assertIsNone(zp.estimate_camera_shift(blank, blank))


class DrawingTests(unittest.TestCase):
    def test_grid_lines_drawn(self):
        frame = np.zeros((200, 400, 3), np.uint8)
        zp.draw_grid(frame)
        self.assertGreater(frame[100, 200].max(), 0)  # x=0.5 line and y=0.5 line cross here
        self.assertEqual(frame[105, 205].max(), 0)  # between grid lines

    def test_render_preview_with_and_without_zones(self):
        frame = np.full((200, 400, 3), 100, np.uint8)
        configured = zp.ZoneConfig("DRAFT", Path("x.json"), tuple(map(tuple, ZONES["road"])), tuple(map(tuple, ZONES["warning_zone"])))
        with_zones = zp.render_preview(frame, configured, ["a", "b"], ["flag"])
        without = zp.render_preview(frame, zp.ZoneConfig("NONE", None), ["a", "b"], ["flag"])
        self.assertEqual(with_zones.shape[1], 400)
        self.assertGreater(with_zones.shape[0], 200)  # header added above
        header = with_zones.shape[0] - 200
        self.assertFalse(np.array_equal(with_zones[header + 150, 50], without[header + 150, 50]))  # zone tint
        self.assertTrue(np.array_equal(frame, np.full((200, 400, 3), 100, np.uint8)))  # input untouched
        flag_rows = np.all(with_zones[:header] == zp.FLAG_COLOUR, axis=2)
        self.assertTrue(flag_rows.any())

    def test_contact_sheet_layout(self):
        tiles = [np.full((300, 600, 3), i * 40, np.uint8) for i in range(4)]
        sheet = zp.make_contact_sheet(tiles, columns=3, tile_width=240)
        self.assertEqual(sheet.shape, (2 * 120, 3 * 240, 3))


class OutputSafetyTests(TempDirTestCase):
    def test_run_dir_is_new_each_time(self):
        now = datetime(2026, 11, 9, 18, 0, 0, tzinfo=timezone.utc)
        first = zp.create_run_dir(self.dir, now)
        (first / "keep.png").write_bytes(b"x")
        second = zp.create_run_dir(self.dir, now)
        self.assertEqual(first.name, "zone_preview_20261109T180000Z")
        self.assertEqual(second.name, "zone_preview_20261109T180000Z_2")
        self.assertEqual((first / "keep.png").read_bytes(), b"x")

    def test_png_writer_never_overwrites(self):
        path = self.dir / "a.png"
        zp.write_png_exclusive(path, np.zeros((10, 10, 3), np.uint8))
        before = path.read_bytes()
        with self.assertRaises(FileExistsError):
            zp.write_png_exclusive(path, np.full((10, 10, 3), 255, np.uint8))
        self.assertEqual(path.read_bytes(), before)
        self.assertIsNotNone(cv2.imread(str(path)))


class EndToEndTests(TempDirTestCase):
    def test_preview_video_writes_frames_and_sheet(self):
        video = self.write_video(frames=30, fps=10.0)
        self.write_config("clip", "Draft test zones")
        run_dir = zp.create_run_dir(self.dir / "out")
        summary = zp.preview_video(video, run_dir, 4, config_dir=self.dir)
        self.assertEqual(summary["frames"], [0, 10, 19, 29])
        self.assertEqual(summary["zone_status"], "DRAFT")
        names = sorted(p.name for p in run_dir.iterdir())
        self.assertEqual(names, [
            "clip_contact_sheet.png", "clip_f0000_t0.00s.png", "clip_f0010_t1.00s.png",
            "clip_f0019_t1.90s.png", "clip_f0029_t2.90s.png",
        ])
        self.assertLess(summary["camera_shift"], zp.MOVING_CAMERA_THRESHOLD)

    def test_moving_camera_video_is_flagged(self):
        video = self.write_video(name="pan.mp4", frames=30, fps=10.0, moving=True)
        summary = zp.preview_video(video, zp.create_run_dir(self.dir / "out"), 3, config_dir=self.dir)
        self.assertEqual(summary["zone_status"], "NONE")
        self.assertGreaterEqual(summary["camera_shift"], zp.MOVING_CAMERA_THRESHOLD)

    def test_main_creates_new_folder_and_leaves_existing_files(self):
        video = self.write_video()
        out = self.dir / "out"
        out.mkdir()
        existing = out / "existing.mp4"
        existing.write_bytes(b"keep")
        self.assertEqual(zp.main([str(video), "--frames", "2", "--output-root", str(out), "--config-dir", str(self.dir)]), 0)
        self.assertEqual(zp.main([str(video), "--frames", "2", "--output-root", str(out), "--config-dir", str(self.dir)]), 0)
        folders = sorted(p.name for p in out.iterdir() if p.is_dir())
        self.assertEqual(len(folders), 2)
        self.assertEqual(existing.read_bytes(), b"keep")

    def test_main_rejects_missing_video(self):
        self.assertEqual(zp.main([str(self.dir / "nope.mp4"), "--output-root", str(self.dir)]), 1)


class IndependenceTests(unittest.TestCase):
    def test_does_not_load_model_detector_tracker_or_warnings(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import zone_preview; "
            "print(sorted(m for m in ('torch', 'video_detector', 'tracker', 'warnings_logic', 'event_log', 'models')"
            " if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
