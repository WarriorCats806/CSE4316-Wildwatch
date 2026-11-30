"""Tests for src/crossing_monitor.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v

The pipeline is run on small synthetic videos with a scripted fake detector, so these tests
do not load the model. Everything is written to temporary folders, never to videos/output
or events/. Set CHECK_MODEL=1 to also run a 5-frame check with the real NanoDetector.
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import crossing_monitor as cm  # noqa: E402
import frame_source  # noqa: E402
import overlay  # noqa: E402
from event_log import EVENTS_DIR, read_events  # noqa: E402
from outbox import Outbox  # noqa: E402
from settings import SettingsError, load_settings  # noqa: E402

WIDTH, HEIGHT, FPS = 320, 240, 10.0
# Warning zone: lower half of the frame. Road: lower 30 %.
ZONES = {
    "road": [[0.0, 0.7], [1.0, 0.7], [1.0, 1.0], [0.0, 1.0]],
    "warning_zone": [[0.0, 0.5], [1.0, 0.5], [1.0, 1.0], [0.0, 1.0]],
}
OUTSIDE = (100, 20, 160, 72)  # feet at y = 0.3
INSIDE = (100, 92, 160, 144)  # feet at y = 0.6 (warning zone, not road)
ON_ROAD = (100, 130, 160, 192)  # feet at y = 0.8


class ScriptedDetector:
    """Returns the detections listed for each successive frame (empty when the script runs out)."""

    def __init__(self, script):
        self.script, self.calls = script, 0

    def __call__(self, frame):
        detections = self.script[self.calls] if self.calls < len(self.script) else []
        self.calls += 1
        return detections


def deer(box, conf=0.9):
    return (box, "deer", conf)


def walking_deer(frames=40):
    """A deer that stands outside the zone, then walks down 6 px per frame onto the road.

    Feet reach the warning-zone edge (y = 120 px) at frame 12 and the road (y = 168 px) at
    frame 20; it stops at frame 24 with its feet at y = 192 px.
    """
    script = []
    for f in range(frames):
        dy = min(max(f - 4, 0) * 6, 120)
        script.append([deer((100, 20 + dy, 160, 72 + dy))])
    return script


class PipelineTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.out, self.events = self.dir / "out", self.dir / "events"
        config = self.dir / "clip.json"
        config.write_text(json.dumps({"location_label": "Test road", "zones": ZONES}), encoding="utf-8")
        self.settings = load_settings(config)

    def tearDown(self):
        self._tmp.cleanup()

    def write_video(self, frames=40, name="clip.mp4"):
        path = self.dir / name
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT))
        for _ in range(frames):
            writer.write(np.full((HEIGHT, WIDTH, 3), 100, np.uint8))
        writer.release()
        return path

    def run_pipeline(self, script, frames=40, **kwargs):
        video = self.write_video(frames)
        summary = cm.process_video(video, self.settings, ScriptedDetector(script), display=False,
                                   output_dir=self.out, events_dir=self.events, **kwargs)
        return summary, read_events(summary.events_path)


class EndToEndTests(PipelineTestCase):
    def test_animal_entering_zone_produces_expected_events(self):
        summary, events = self.run_pipeline(walking_deer())
        self.assertEqual(summary.frames_processed, 40)
        self.assertEqual([e["event_type"] for e in events],
                         ["run_started", "track_started", "warning_triggered", "crossing", "track_ended", "run_finished"])
        started, warning, crossing, ended = events[1], events[2], events[3], events[4]
        self.assertEqual((started["frame_index"], started["track_id"], started["first_seen_frame"]), (2, 1, 0))
        self.assertEqual(started["zone"], {"in_warning_zone": False, "in_road": False})
        self.assertEqual((warning["frame_index"], warning["reason"]), (12, "entered"))
        self.assertEqual(warning["video_time_s"], 1.2)
        self.assertEqual(warning["zone"], {"in_warning_zone": True, "in_road": False})
        self.assertEqual(warning["animal_class"], "deer")
        self.assertEqual(warning["model_class"], "deer")
        # Feet reach the road (y = 168 px) at frame 20, 0.8 s of video after the warning at frame 12.
        self.assertEqual((crossing["frame_index"], crossing["reason"], crossing["track_id"]), (20, "entered_road", 1))
        self.assertEqual(crossing["zone"], {"in_warning_zone": True, "in_road": True})
        self.assertEqual((crossing["warning_triggered"], crossing["warning_lead_s"]), (True, 0.8))
        self.assertEqual(crossing["warning_triggered_at"], warning["recorded_at"])
        self.assertEqual((ended["end_reason"], ended["last_seen_frame"], ended["detections"]), ("video_end", 39, 40))
        self.assertEqual(ended["zone"], {"in_warning_zone": True, "in_road": True})
        self.assertEqual(ended["warning_count"], 1)
        self.assertEqual(summary.event_counts, {"track_started": 1, "warning_triggered": 1, "crossing": 1, "track_ended": 1})
        self.assertEqual((summary.crossings_by_class, summary.queued), ({"deer": 1}, 0))

    def test_run_records_describe_the_run(self):
        summary, events = self.run_pipeline([[deer(OUTSIDE)]] * 5, frames=12)
        run_started, run_finished = events[0], events[-1]
        self.assertEqual((run_started["frame_width"], run_started["frame_height"], run_started["fps"]), (WIDTH, HEIGHT, FPS))
        self.assertEqual(run_started["zones"]["warning_zone"], ZONES["warning_zone"])
        self.assertEqual(run_started["target_classes"], list(("deer", "unknown cervid", "coyote", "fox", "unknown canid", "bobcat", "mountain lion", "unknown cat", "rabbit", "lagomorph", "domestic dog", "turkey")))
        self.assertEqual(run_started["settings"]["tracker"]["max_missed_frames"], 15)
        self.assertEqual(run_started["location_label"], "Test road")
        self.assertEqual((run_finished["frames_processed"], run_finished["stopped_by_user"]), (12, False))
        self.assertEqual(run_started["model"], "NanoDetector_YOLOv5m_v1.pt")  # a detector without its own name

    def test_run_records_the_detectors_own_model_file(self):
        """The AI HAT+ detector names the .hef it runs, so the record does not claim the .pt."""
        video = self.write_video(5)
        detect = ScriptedDetector([])
        detect.model_name = "NanoDetector_YOLOv5m_v1.hef"
        summary = cm.process_video(video, self.settings, detect, display=False,
                                   output_dir=self.out, events_dir=self.events)
        self.assertEqual(read_events(summary.events_path)[0]["model"], "NanoDetector_YOLOv5m_v1.hef")

    def test_animal_that_leaves_is_ended_as_lost(self):
        script = [[deer(INSIDE)]] * 5 + [[]] * 35
        _, events = self.run_pipeline(script)
        self.assertEqual([e["event_type"] for e in events],
                         ["run_started", "track_started", "warning_triggered", "track_ended", "run_finished"])
        self.assertEqual(events[2]["reason"], "first_seen_inside")
        ended = events[3]
        self.assertEqual((ended["end_reason"], ended["last_seen_frame"], ended["frame_index"]), ("lost", 4, 20))

    def test_non_target_classes_are_ignored(self):
        # elk is a NanoDetector class but not a target; people and vehicles are never targets.
        script = [[((100, 92, 160, 144), "elk", 0.95), ((10, 92, 60, 144), "vehicle", 0.9),
                   ((200, 92, 240, 144), "human", 0.9)]] * 20
        summary, events = self.run_pipeline(script, frames=20)
        self.assertEqual([e["event_type"] for e in events], ["run_started", "run_finished"])
        self.assertEqual(summary.event_counts["warning_triggered"], 0)

    def test_second_box_nested_on_one_deer_is_one_animal(self):
        """The model sometimes adds a larger box of the same class around one deer (deer + feeder).
        Without the duplicate filter it would become a second track: two warnings, two crossings."""
        script = []
        for frame in walking_deer():
            x1, y1, x2, y2 = frame[0][0]
            oversized = ((x1 - 40, y1 - 20, x2 + 60, y2 + 10), "deer", 0.95)  # stronger than the tight box
            script.append([oversized, frame[0]])
        summary, events = self.run_pipeline(script)
        self.assertEqual(summary.event_counts["track_started"], 1)
        self.assertEqual(summary.event_counts["crossing"], 1)
        started = next(e for e in events if e["event_type"] == "track_started")
        self.assertEqual(started["bbox"]["x1"], 100)  # the tight box was kept, not the oversized one

    def test_classes_keep_separate_tracks(self):
        script = [[deer(INSIDE), ((200, 92, 260, 144), "fox", 0.8), ((20, 20, 80, 72), "domestic dog", 0.7)]] * 10
        _, events = self.run_pipeline(script, frames=10)
        started = {e["track_id"]: e["animal_class"] for e in events if e["event_type"] == "track_started"}
        self.assertEqual(sorted(started.values()), ["deer", "domestic dog", "fox"])
        warned = sorted(e["animal_class"] for e in events if e["event_type"] == "warning_triggered")
        self.assertEqual(warned, ["deer", "fox"])  # the dog is outside the zone

    def test_no_animals_no_events(self):
        summary, events = self.run_pipeline([], frames=8)
        self.assertEqual([e["event_type"] for e in events], ["run_started", "run_finished"])
        self.assertEqual(summary.frames_processed, 8)


class OutputVideoTests(PipelineTestCase):
    def test_output_matches_input_size_rate_and_length(self):
        summary, _ = self.run_pipeline([[deer(INSIDE)]] * 40)
        capture = cv2.VideoCapture(str(summary.output_path))
        try:
            self.assertEqual(int(capture.get(cv2.CAP_PROP_FRAME_WIDTH)), WIDTH)
            self.assertEqual(int(capture.get(cv2.CAP_PROP_FRAME_HEIGHT)), HEIGHT)
            self.assertAlmostEqual(capture.get(cv2.CAP_PROP_FPS), FPS, places=1)
            self.assertEqual(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), 40)
        finally:
            capture.release()
        self.assertEqual(summary.output_path, self.out / "clip_monitored.mp4")

    def test_output_is_annotated(self):
        # Outside until frame 12, then inside: the banner appears only in the later frames.
        summary, _ = self.run_pipeline(walking_deer())
        capture = cv2.VideoCapture(str(summary.output_path))
        frames = []
        while True:
            ok, frame = capture.read()
            if not ok:
                break
            frames.append(frame)
        capture.release()

        def near(pixel, colour):
            return np.abs(pixel.astype(int) - np.array(colour)).max() < 60  # video compression tolerance

        self.assertFalse(near(frames[5][3, WIDTH - 5], overlay.BANNER_COLOUR))
        self.assertTrue(near(frames[30][3, WIDTH - 5], overlay.BANNER_COLOUR))
        # Box edges are 1 px wide and blurred by video compression, so compare colour
        # channels around the left edge (x = 100) instead of matching an exact colour.
        outside_edge = frames[5][50, 98:103].astype(int)  # BGR
        inside_edge = frames[30][166, 98:103].astype(int)
        self.assertGreater((outside_edge[:, 1] - outside_edge[:, 2]).max(), 40)  # green box outside the zone
        self.assertGreater((inside_edge[:, 2] - inside_edge[:, 1]).max(), 60)  # red box inside the zone
        self.assertLess((outside_edge[:, 2] - outside_edge[:, 1]).max(), 20)  # and not red

    def test_never_overwrites_previous_outputs(self):
        first, _ = self.run_pipeline([[deer(INSIDE)]] * 5, frames=6)
        size_before = first.output_path.stat().st_size
        events_before = first.events_path.read_bytes()
        second = cm.process_video(self.dir / "clip.mp4", self.settings, ScriptedDetector([]), display=False,
                                  output_dir=self.out, events_dir=self.events)
        self.assertEqual(second.output_path.name, "clip_monitored_2.mp4")
        self.assertNotEqual(second.events_path, first.events_path)
        self.assertEqual(first.output_path.stat().st_size, size_before)
        self.assertEqual(first.events_path.read_bytes(), events_before)

    def test_max_frames_stops_early(self):
        summary, events = self.run_pipeline([[deer(INSIDE)]] * 40, max_frames=7)
        self.assertEqual(summary.frames_processed, 7)
        self.assertEqual(events[-1]["frames_processed"], 7)
        self.assertEqual([e["end_reason"] for e in events if e["event_type"] == "track_ended"], ["video_end"])

    def test_unreadable_video_raises(self):
        with self.assertRaises(OSError):
            cm.process_video(self.dir / "missing.mp4", self.settings, ScriptedDetector([]), display=False,
                             output_dir=self.out, events_dir=self.events)
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))


class CommandLineTests(PipelineTestCase):
    def test_missing_video_and_missing_config_fail_cleanly(self):
        self.assertEqual(cm.main([str(self.dir / "nope.mp4"), "--no-display"]), 1)
        video = self.write_video(3, name="unconfigured_clip.mp4")
        self.assertEqual(cm.main([str(video), "--no-display"]), 1)  # no config/unconfigured_clip.json
        self.assertEqual(cm.main([str(video), "--no-display", "--max-frames", "0"]), 2)

    def test_unique_output_path(self):
        self.out.mkdir()
        (self.out / "a_monitored.mp4").write_bytes(b"x")
        (self.out / "a_monitored_2.mp4").write_bytes(b"x")
        self.assertEqual(cm.unique_output_path(Path("a.mp4"), self.out).name, "a_monitored_3.mp4")
        self.assertEqual(cm.unique_output_path(Path("b.mp4"), self.out).name, "b_monitored.mp4")

    def test_default_output_locations(self):
        self.assertEqual(cm.OUTPUT_DIR, PROJECT_ROOT / "videos" / "output")
        self.assertEqual(EVENTS_DIR, PROJECT_ROOT / "events")

    def test_importing_the_pipeline_does_not_load_the_model(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import crossing_monitor; "
            "print(sorted(m for m in ('torch', 'video_detector', 'models') if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


def two_deer_walking(frames=40):
    """Two deer side by side walking onto the road together (a small herd)."""
    script = []
    for f in range(frames):
        dy = min(max(f - 4, 0) * 6, 120)
        script.append([deer((20, 20 + dy, 80, 72 + dy)), deer((220, 20 + dy, 280, 72 + dy))])
    return script


class CrossingQueueTests(PipelineTestCase):
    def setUp(self):
        super().setUp()
        self.outbox = Outbox(self.dir / "queue" / "outbox.sqlite3")

    def tearDown(self):
        self.outbox.close()
        super().tearDown()

    def crossings(self, events):
        return [e for e in events if e["event_type"] == "crossing"]

    def test_crossing_is_queued_with_dashboard_fields(self):
        summary, events = self.run_pipeline(walking_deer(), outbox=self.outbox, device_id="test-unit")
        self.assertEqual(summary.queued, 1)
        [queued] = self.outbox.pending()
        [crossing] = self.crossings(events)
        payload = queued.payload
        self.assertEqual(queued.kind, "crossing")
        self.assertEqual(payload["id"], queued.id)
        self.assertEqual((payload["event_type"], payload["animal_class"], payload["track_id"]), ("crossing", "deer", 1))
        self.assertEqual((payload["device_id"], payload["source_live"], payload["status"]), ("test-unit", False, "new"))
        self.assertEqual((payload["warning_triggered"], payload["warning_lead_s"]), (True, 0.8))
        self.assertEqual(payload["detected_at"], crossing["detected_at"])
        self.assertEqual(payload["run_id"], crossing["run_id"])
        dashboard_fields = {"id", "detected_at", "animal_class", "confidence", "location_label", "warning_triggered",
                            "warning_triggered_at", "image_url", "notes", "status"}
        self.assertLessEqual(dashboard_fields, set(payload))

    def test_queued_crossing_carries_a_jpeg_snapshot(self):
        import base64
        self.run_pipeline(walking_deer(), outbox=self.outbox)
        [queued] = self.outbox.pending()
        jpeg = base64.b64decode(queued.payload["image_jpeg_base64"])
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        self.assertIsNotNone(image)
        self.assertEqual((image.shape[1], image.shape[0]),
                         (queued.payload["image_width"], queued.payload["image_height"]))

    def test_people_and_vehicles_are_only_used_for_blurring(self):
        """A person walking with the deer is never tracked, logged or counted."""
        script = [frame + [((165, box[1], 200, box[3]), "human", 0.9), ((0, 150, 60, 200), "vehicle", 0.8)]
                  for frame in walking_deer() for box in [frame[0][0]]]
        summary, events = self.run_pipeline(script, outbox=self.outbox)
        self.assertEqual({e["animal_class"] for e in events if "animal_class" in e}, {"deer"})
        self.assertEqual((summary.crossings_by_class, summary.queued), ({"deer": 1}, 1))
        self.assertIn("image_jpeg_base64", self.outbox.pending()[0].payload)

    def test_each_animal_in_a_herd_is_a_crossing(self):
        summary, events = self.run_pipeline(two_deer_walking(), outbox=self.outbox)
        self.assertEqual(sorted(e["track_id"] for e in self.crossings(events)), [1, 2])
        self.assertEqual((summary.crossings_by_class, summary.queued), ({"deer": 2}, 2))

    def test_animal_first_seen_on_the_road(self):
        _, events = self.run_pipeline([[deer(ON_ROAD)]] * 10, outbox=self.outbox)
        [crossing] = self.crossings(events)
        self.assertEqual(crossing["reason"], "first_seen_on_road")
        self.assertEqual((crossing["warning_triggered"], crossing["warning_lead_s"]), (True, 0.0))

    def test_animal_in_the_warning_zone_only_is_not_a_crossing(self):
        summary, events = self.run_pipeline([[deer(INSIDE)]] * 20, outbox=self.outbox)
        self.assertEqual((self.crossings(events), summary.queued, self.outbox.counts()["pending"]), ([], 0, 0))

    def test_without_an_outbox_crossings_are_only_logged(self):
        summary, events = self.run_pipeline(walking_deer())
        self.assertEqual((len(self.crossings(events)), summary.queued), (1, 0))


class FakeCamera:
    """A live source: hands out ``frames`` blank frames, advancing a fake clock by ``step`` s per frame.

    ``interrupt_at`` raises KeyboardInterrupt (Ctrl+C) on that read.
    """

    def __init__(self, frames=40, step=0.5, interrupt_at=None):
        self.remaining, self.step, self.interrupt_at, self.reads, self.now = frames, step, interrupt_at, 0, 100.0
        self.info = frame_source.SourceInfo(name="picamera", live=True, fps=30.0, width=WIDTH, height=HEIGHT,
                                               frame_count=None, description="fake camera")

    def clock(self):
        return self.now

    def read(self):
        self.reads += 1
        if self.interrupt_at is not None and self.reads == self.interrupt_at:
            raise KeyboardInterrupt
        if self.remaining == 0:
            return None
        self.remaining -= 1
        self.now += self.step
        return np.full((HEIGHT, WIDTH, 3), 100, np.uint8)


class CameraFeedTests(PipelineTestCase):
    def run_camera(self, script, camera, **kwargs):
        summary = cm.process_source(camera, self.settings, ScriptedDetector(script), display=False,
                                    output_dir=self.out, events_dir=self.events, clock=camera.clock, **kwargs)
        return summary, read_events(summary.events_path)

    def test_timing_uses_the_clock_and_tracks_end_as_run_stopped(self):
        summary, events = self.run_camera(walking_deer(), FakeCamera(40, step=0.5))
        self.assertTrue(summary.live)
        warning = next(e for e in events if e["event_type"] == "warning_triggered")
        self.assertEqual((warning["frame_index"], warning["video_time_s"]), (12, 6.0))  # 12 frames x 0.5 s
        ended = next(e for e in events if e["event_type"] == "track_ended")
        self.assertEqual(ended["end_reason"], "run_stopped")
        self.assertEqual(ended["video_time_s"], 19.5)
        self.assertEqual(events[0]["source"], {"description": "fake camera", "live": True, "video_saved": False})
        self.assertEqual(events[0]["video"], "picamera")
        self.assertTrue(summary.events_path.name.startswith("picamera_"))

    def test_no_video_is_saved_unless_asked(self):
        summary, _ = self.run_camera([[deer(INSIDE)]] * 5, FakeCamera(5))
        self.assertIsNone(summary.output_path)
        self.assertFalse(self.out.exists() and any(self.out.iterdir()))

    def test_saved_video_plays_at_the_measured_rate(self):
        summary, events = self.run_camera([[deer(INSIDE)]] * 25, FakeCamera(25, step=0.5), save_video=True)
        self.assertEqual(summary.output_path.name, "picamera_monitored.mp4")
        capture = cv2.VideoCapture(str(summary.output_path))
        self.assertEqual(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), 25)
        self.assertAlmostEqual(capture.get(cv2.CAP_PROP_FPS), 2.0, places=1)
        capture.release()
        self.assertTrue(events[0]["source"]["video_saved"])

    def test_short_saved_run_still_writes_every_frame(self):
        summary, _ = self.run_camera([[]] * 3, FakeCamera(3), save_video=True)
        capture = cv2.VideoCapture(str(summary.output_path))
        self.assertEqual(int(capture.get(cv2.CAP_PROP_FRAME_COUNT)), 3)
        capture.release()

    def test_ctrl_c_stops_cleanly_and_keeps_events(self):
        summary, events = self.run_camera([[deer(INSIDE)]] * 40, FakeCamera(40, interrupt_at=8))
        self.assertTrue(summary.stopped_by_user)
        self.assertEqual(summary.frames_processed, 7)
        self.assertEqual([e["event_type"] for e in events][-2:], ["track_ended", "run_finished"])
        self.assertEqual(events[-1]["stopped_by_user"], True)

    def test_camera_crossings_are_marked_as_live_in_the_queue(self):
        with Outbox(self.dir / "q.sqlite3") as box:
            summary, _ = self.run_camera(walking_deer(), FakeCamera(40), outbox=box, device_id="pi")
            [queued] = box.pending()
        self.assertEqual(summary.queued, 1)
        self.assertEqual((queued.payload["source_live"], queued.payload["device_id"]), (True, "pi"))
        self.assertEqual(queued.payload["warning_lead_s"], 4.0)  # 8 frames x 0.5 s of clock time

    def test_max_frames_limits_a_camera_run(self):
        summary, _ = self.run_camera([], FakeCamera(1000), max_frames=6)
        self.assertEqual(summary.frames_processed, 6)

    def test_command_line_camera_sources(self):
        self.assertEqual(cm.source_name(cm.parse_source("webcam:3")), "webcam3")
        self.assertEqual(cm.source_name(cm.parse_source("picamera")), "picamera")
        self.assertEqual(cm.parse_size("640x360"), (640, 360))
        with self.assertRaises(SystemExit):
            with mock.patch("sys.stderr"):
                cm.main(["webcam", "--camera-size", "big"])
        # A missing settings file fails cleanly before touching the camera or model.
        self.assertEqual(cm.main(["picamera", "--no-display", "--config", "config/does_not_exist.json"]), 1)
        self.assertEqual(cm.main(["webcam", "--camera-fps", "0"]), 2)


class StartUploaderTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_missing_upload_settings_leave_upload_off(self):
        with mock.patch("sys.stdout"):
            self.assertIsNone(cm.start_uploader(self.dir / "q.sqlite3", env_path=self.dir / "none.env"))

    def test_missing_upload_settings_are_an_error_when_upload_was_asked_for(self):
        with self.assertRaises(ValueError):
            cm.start_uploader(self.dir / "q.sqlite3", required=True, env_path=self.dir / "none.env")

    def test_upload_without_the_queue_is_refused(self):
        with mock.patch("sys.stderr"):
            self.assertEqual(cm.main(["webcam", "--upload", "--no-queue",
                                      "--config", "config/simulated_wildlife_road3.json"]), 2)


@unittest.skipUnless(os.environ.get("CHECK_MODEL") == "1", "set CHECK_MODEL=1 to run with the real NanoDetector")
class RealModelTests(PipelineTestCase):
    def test_five_frames_with_real_detector(self):
        video = PROJECT_ROOT / "videos" / "input" / "simulated_wildlife_road3.mp4"
        settings = load_settings(PROJECT_ROOT / "config" / "simulated_wildlife_road3.json")
        detect, _ = cm.build_detector(settings, "cpu")
        summary = cm.process_video(video, settings, detect, display=False, max_frames=5,
                                   output_dir=self.out, events_dir=self.events)
        self.assertEqual(summary.frames_processed, 5)
        events = read_events(summary.events_path)
        self.assertEqual(events[0]["model"], "NanoDetector_YOLOv5m_v1.pt")
        self.assertEqual({e["animal_class"] for e in events if e["event_type"] == "track_started"}, {"deer"})

    def test_settings_decide_which_species_are_kept(self):
        """The deer in this clip is dropped when the settings file only lists fox."""
        video = PROJECT_ROOT / "videos" / "input" / "simulated_wildlife_road3.mp4"
        config = self.dir / "fox_only.json"
        zones = json.loads((PROJECT_ROOT / "config" / "simulated_wildlife_road3.json").read_text(encoding="utf-8"))["zones"]
        config.write_text(json.dumps({"location_label": "x", "zones": zones, "target_classes": ["fox"]}), encoding="utf-8")
        detect, _ = cm.build_detector(load_settings(config), "cpu")
        summary = cm.process_video(video, load_settings(config), detect, display=False, max_frames=5,
                                   output_dir=self.out, events_dir=self.events)
        self.assertEqual(summary.event_counts["track_started"], 0)


if __name__ == "__main__":
    unittest.main()
