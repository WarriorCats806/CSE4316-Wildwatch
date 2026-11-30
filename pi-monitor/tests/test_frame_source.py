"""Tests for src/frame_source.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v

Cameras are replaced by fakes, so these tests need no camera and no Raspberry Pi.
"""

import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import frame_source as fs  # noqa: E402


class ParseSourceTests(unittest.TestCase):
    def test_keywords_and_paths(self):
        self.assertEqual(fs.parse_source("picamera"), fs.SourceSpec("picamera"))
        self.assertEqual(fs.parse_source(" PiCamera "), fs.SourceSpec("picamera"))
        self.assertEqual(fs.parse_source("webcam"), fs.SourceSpec("webcam", index=0))
        self.assertEqual(fs.parse_source("webcam:2"), fs.SourceSpec("webcam", index=2))
        self.assertEqual(fs.parse_source("videos/input/a.mp4"), fs.SourceSpec("file", path=Path("videos/input/a.mp4")))
        self.assertEqual(fs.parse_source("webcam.mp4").kind, "file")
        self.assertEqual(fs.parse_source("webcam:x").kind, "file")


class VideoFileSourceTests(unittest.TestCase):
    def test_reads_every_frame_then_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "clip.mp4"
            writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 12.0, (64, 48))
            for _ in range(5):
                writer.write(np.zeros((48, 64, 3), np.uint8))
            writer.release()
            with fs.VideoFileSource(path) as source:
                info = source.info
                frames = [source.read() for _ in range(6)]
        self.assertEqual((info.name, info.log_name, info.live), ("clip", "clip.mp4", False))
        self.assertEqual((info.width, info.height, info.fps, info.frame_count), (64, 48, 12.0, 5))
        self.assertTrue(all(frame is not None for frame in frames[:5]))
        self.assertIsNone(frames[5])

    def test_missing_file_raises(self):
        with self.assertRaises(OSError):
            fs.VideoFileSource(Path("does/not/exist.mp4"))


class FakeCapture:
    """Stands in for cv2.VideoCapture. ``results`` lists what successive read() calls return."""

    def __init__(self, results, opened=True):
        self.results, self.opened, self.released, self.props = list(results), opened, False, {}

    def isOpened(self):
        return self.opened

    def set(self, prop, value):
        self.props[prop] = value
        return True

    def read(self):
        return self.results.pop(0) if self.results else (False, None)

    def release(self):
        self.released = True


def frame(width=160, height=90, value=0):
    return np.full((height, width, 3), value, np.uint8)


class WebcamSourceTests(unittest.TestCase):
    def test_size_comes_from_the_first_frame_and_it_is_not_lost(self):
        capture = FakeCapture([(True, frame(value=1)), (True, frame(value=2))])
        source = fs.WebcamSource(1, (1280, 720), 15.0, capture_factory=lambda index: capture)
        self.assertEqual((source.info.name, source.info.live), ("webcam1", True))
        self.assertEqual((source.info.width, source.info.height, source.info.frame_count), (160, 90, None))
        self.assertEqual(capture.props[cv2.CAP_PROP_FRAME_WIDTH], 1280)
        self.assertEqual(source.read()[0, 0, 0], 1)
        self.assertEqual(source.read()[0, 0, 0], 2)

    def test_dropped_frames_are_retried_then_the_feed_ends(self):
        capture = FakeCapture([(True, frame())] + [(False, None)] * 3 + [(True, frame(value=7))])
        source = fs.WebcamSource(capture_factory=lambda index: capture)
        source.read()
        self.assertEqual(source.read()[0, 0, 0], 7)  # three dropped frames skipped
        self.assertIsNone(source.read())  # nothing more: gives up after the retry limit
        source.close()
        self.assertTrue(capture.released)

    def test_unopened_or_silent_camera_raises(self):
        with self.assertRaises(OSError):
            fs.WebcamSource(capture_factory=lambda index: FakeCapture([], opened=False))
        silent = FakeCapture([])
        with self.assertRaises(OSError):
            fs.WebcamSource(capture_factory=lambda index: silent)
        self.assertTrue(silent.released)


class FakePicamera2:
    instances = []

    def __init__(self, with_autofocus=True):
        self.camera_controls = {"AfMode": (0, 2, 0)} if with_autofocus else {}
        self.config_args = None
        self.started = self.stopped = self.closed = False
        FakePicamera2.instances.append(self)

    def create_video_configuration(self, main, controls):
        self.config_args = (main, controls)
        return {"main": main, "controls": controls}

    def configure(self, config):
        self.configured = config

    def start(self):
        self.started = True

    def capture_array(self, stream):
        assert stream == "main"
        width, height = self.config_args[0]["size"]
        padded = np.zeros((height, width + 16, 4), np.uint8)  # stride padding + extra channel
        padded[:, :width, :3] = 9
        return padded

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True


def fake_picamera2_module(with_autofocus=True):
    return types.SimpleNamespace(Picamera2=lambda: FakePicamera2(with_autofocus))


class PiCameraSourceTests(unittest.TestCase):
    def test_configures_bgr_frames_at_the_requested_size_and_rate(self):
        source = fs.PiCameraSource((640, 360), 20.0, picamera2_module=fake_picamera2_module())
        camera = FakePicamera2.instances[-1]
        main, controls = camera.config_args
        self.assertEqual(main, {"size": (640, 360), "format": "RGB888"})
        self.assertEqual(controls, {"FrameRate": 20.0, "AfMode": 2})
        self.assertTrue(camera.started)
        self.assertEqual((source.info.name, source.info.live, source.info.width, source.info.height),
                         ("picamera", True, 640, 360))
        image = source.read()
        self.assertEqual(image.shape, (360, 640, 3))
        self.assertTrue(image.flags["C_CONTIGUOUS"])
        self.assertTrue((image == 9).all())
        source.close()
        self.assertTrue(camera.stopped and camera.closed)

    def test_no_autofocus_control_when_the_camera_has_none(self):
        fs.PiCameraSource(picamera2_module=fake_picamera2_module(with_autofocus=False))
        self.assertNotIn("AfMode", FakePicamera2.instances[-1].config_args[1])

    def test_missing_picamera2_gives_a_clear_error(self):
        with mock.patch.dict(sys.modules, {"picamera2": None}):
            with self.assertRaises(RuntimeError) as caught:
                fs.PiCameraSource()
        self.assertIn("webcam", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
