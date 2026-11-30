"""Tests for src/event_log.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v

All tests write to temporary folders; none write to the project's events/ folder.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from event_log import EVENTS_DIR, EventLog, TrackSnapshot, format_utc, read_events  # noqa: E402

ISO_UTC = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z$")
START = datetime(2026, 11, 9, 15, 30, 12, tzinfo=timezone.utc)
VIDEO = "videos/input/simulated_wildlife_road3.mp4"


class FakeClock:
    """Returns START, then 250 ms later on every call."""

    def __init__(self, start=START, step=timedelta(milliseconds=250)):
        self.now, self.step = start, step

    def __call__(self):
        current = self.now
        self.now += self.step
        return current


def snapshot(track_id=1, confidence=0.9566, box=(164, 204, 268, 274), inside=True, road=False, cls="deer"):
    return TrackSnapshot(track_id, cls, cls, confidence, box, inside, road)


def dashboard_detection_fields():
    """Field names of the Detection type in the dashboard (read only)."""
    source = (PROJECT_ROOT / "dashboard" / "src" / "types.ts").read_text(encoding="utf-8")
    block = re.search(r"export type Detection = \{(.*?)\};", source, re.S).group(1)
    return re.findall(r"^\s*(\w+):", block, re.M)


class EventLogTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def new_log(self, clock=None, video=VIDEO):
        return EventLog(video, "Test road", events_dir=self.dir, clock=clock or FakeClock())

    def write_full_run(self, log):
        """A small run: two tracks, two warnings (one of each reason), both tracks end."""
        log.run_started(
            fps=30.0, frame_size=(440, 706), frame_count=223, model="NanoDetector_YOLOv5m_v1.pt",
            target_classes=["deer", "fox", "domestic dog"],
            zones={"road": [(0, 0.5), (1, 0.5), (1, 1)], "warning_zone": [(0, 0.4), (1, 0.4), (1, 1)]},
            settings_files=["config/default.json", "config/simulated_wildlife_road3.json"],
        )
        log.track_started(snapshot(1, inside=True), frame_index=2, video_time=2 / 30, first_seen_frame=0)
        log.warning_triggered(snapshot(1, inside=True), frame_index=2, video_time=2 / 30, reason="first_seen_inside")
        log.track_started(snapshot(2, inside=False, box=(286, 210, 356, 278)), frame_index=2, video_time=2 / 30, first_seen_frame=0)
        log.warning_triggered(snapshot(2, inside=True), frame_index=40, video_time=40 / 30, reason="entered")
        log.track_ended(
            snapshot(2, confidence=0.88), frame_index=97, video_time=97 / 30, first_seen_frame=0, first_seen_time=0.0,
            last_seen_frame=81, last_seen_time=81 / 30, detections=82, end_reason="lost",
        )
        log.track_ended(
            snapshot(1, confidence=0.93), frame_index=222, video_time=222 / 30, first_seen_frame=0, first_seen_time=0.0,
            last_seen_frame=149, last_seen_time=149 / 30, detections=145, end_reason="video_end",
        )
        log.run_finished(frames_processed=223, stopped_by_user=False)


class FileTests(EventLogTestCase):
    def test_file_name_and_location(self):
        with self.new_log() as log:
            pass
        self.assertEqual(log.path, self.dir / "simulated_wildlife_road3_20261109T153012Z.jsonl")
        self.assertEqual(log.run_id, "simulated_wildlife_road3_20261109T153012Z")
        self.assertTrue(log.path.exists())

    def test_default_folder_is_project_events(self):
        self.assertEqual(EVENTS_DIR, PROJECT_ROOT / "events")

    def test_never_overwrites_existing_file(self):
        existing = self.dir / "simulated_wildlife_road3_20261109T153012Z.jsonl"
        existing.write_text('{"keep": "me"}\n', encoding="utf-8")
        before = existing.stat().st_mtime_ns
        with self.new_log() as log:
            log.run_finished(frames_processed=0, stopped_by_user=False)
        self.assertEqual(log.path.name, "simulated_wildlife_road3_20261109T153012Z_2.jsonl")
        self.assertEqual(existing.read_text(encoding="utf-8"), '{"keep": "me"}\n')
        self.assertEqual(existing.stat().st_mtime_ns, before)

    def test_runs_started_in_same_second_get_unique_files(self):
        paths = []
        for _ in range(3):
            with self.new_log() as log:
                log.run_finished(frames_processed=1, stopped_by_user=False)
            paths.append(log.path.name)
        self.assertEqual(paths, [
            "simulated_wildlife_road3_20261109T153012Z.jsonl",
            "simulated_wildlife_road3_20261109T153012Z_2.jsonl",
            "simulated_wildlife_road3_20261109T153012Z_3.jsonl",
        ])
        for name in paths:
            self.assertEqual(len(read_events(self.dir / name)), 1)

    def test_old_files_are_kept(self):
        older = self.dir / "turkey_crossing_20261101T000000Z.jsonl"
        older.write_text("{}\n", encoding="utf-8")
        with self.new_log() as log:
            self.write_full_run(log)
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), [log.path.name, older.name])

    def test_records_are_flushed_immediately(self):
        log = self.new_log()
        log.run_finished(frames_processed=5, stopped_by_user=True)
        self.assertEqual(len(read_events(log.path)), 1)  # readable before close
        log.close()

    def test_writing_after_close_fails(self):
        log = self.new_log()
        log.close()
        with self.assertRaises(ValueError):
            log.run_finished(frames_processed=0, stopped_by_user=False)


class FormatTests(EventLogTestCase):
    def test_every_line_is_one_valid_json_object(self):
        with self.new_log() as log:
            self.write_full_run(log)
        raw = log.path.read_bytes()
        self.assertTrue(raw.endswith(b"\n"))
        self.assertNotIn(b"\r\n", raw)
        lines = raw.decode("utf-8").splitlines()
        self.assertEqual(len(lines), 8)
        for line in lines:
            record = json.loads(line)
            self.assertIsInstance(record, dict)
            self.assertEqual(record["schema_version"], 1)
            self.assertEqual(record["run_id"], log.run_id)

    def test_event_types_in_order(self):
        with self.new_log() as log:
            self.write_full_run(log)
        self.assertEqual([r["event_type"] for r in read_events(log.path)], [
            "run_started", "track_started", "warning_triggered", "track_started",
            "warning_triggered", "track_ended", "track_ended", "run_finished",
        ])

    def test_utc_timestamps_are_iso_8601_with_z(self):
        with self.new_log() as log:
            self.write_full_run(log)
        for record in read_events(log.path):
            for key in ("recorded_at", "detected_at", "warning_triggered_at"):
                value = record.get(key)
                if value is None:
                    continue
                with self.subTest(event=record["event_type"], key=key):
                    self.assertRegex(value, ISO_UTC)
                    self.assertEqual(datetime.fromisoformat(value).utcoffset(), timedelta(0))

    def test_format_utc_converts_other_time_zones_and_rejects_naive(self):
        eastern = timezone(timedelta(hours=-5))
        self.assertEqual(format_utc(datetime(2026, 11, 9, 10, 0, 0, 500000, tzinfo=eastern)), "2026-11-09T15:00:00.500Z")
        with self.assertRaises(ValueError):
            format_utc(datetime(2026, 11, 9, 10, 0, 0))

    def test_video_time_and_frame_recorded(self):
        with self.new_log() as log:
            self.write_full_run(log)
        warning = [r for r in read_events(log.path) if r["event_type"] == "warning_triggered"][1]
        self.assertEqual(warning["frame_index"], 40)
        self.assertEqual(warning["video_time_s"], 1.333)

    def test_track_fields(self):
        with self.new_log() as log:
            self.write_full_run(log)
        started = read_events(log.path)[1]
        self.assertEqual(started["track_id"], 1)
        self.assertEqual(started["animal_class"], "deer")
        self.assertEqual(started["model_class"], "deer")
        self.assertEqual(started["confidence"], 0.957)
        self.assertEqual(started["bbox"], {"x1": 164, "y1": 204, "x2": 268, "y2": 274})
        self.assertEqual(started["zone"], {"in_warning_zone": True, "in_road": False})
        self.assertEqual(started["first_seen_frame"], 0)
        self.assertEqual(started["location_label"], "Test road")

    def test_run_records_hold_zones_and_counts(self):
        with self.new_log() as log:
            self.write_full_run(log)
        records = read_events(log.path)
        started, finished = records[0], records[-1]
        self.assertEqual((started["frame_width"], started["frame_height"], started["fps"]), (440, 706, 30.0))
        self.assertEqual(started["zones"]["warning_zone"], [[0, 0.4], [1, 0.4], [1, 1]])
        self.assertEqual(started["target_classes"], ["deer", "fox", "domestic dog"])
        self.assertEqual(finished["event_counts"], {"track_started": 2, "warning_triggered": 2, "crossing": 0, "track_ended": 2})
        self.assertEqual(finished["frames_processed"], 223)


class ConfidenceTests(EventLogTestCase):
    def test_confidence_rounded_to_three_decimals(self):
        with self.new_log() as log:
            record = log.track_started(snapshot(confidence=0.95664), frame_index=0, video_time=0.0, first_seen_frame=0)
        self.assertEqual(record["confidence"], 0.957)

    def test_confidence_edges_accepted(self):
        with self.new_log() as log:
            for value in (0.0, 1.0):
                self.assertEqual(log.track_started(snapshot(confidence=value), frame_index=0, video_time=0.0, first_seen_frame=0)["confidence"], value)

    def test_out_of_range_confidence_rejected_and_not_written(self):
        log = self.new_log()
        for value in (1.2, -0.1, float("nan"), float("inf")):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    log.track_started(snapshot(confidence=value), frame_index=0, video_time=0.0, first_seen_frame=0)
        log.close()
        self.assertEqual(read_events(log.path), [])

    def test_all_written_confidences_in_range(self):
        with self.new_log() as log:
            self.write_full_run(log)
        for record in read_events(log.path):
            if "confidence" in record:
                self.assertGreaterEqual(record["confidence"], 0.0)
                self.assertLessEqual(record["confidence"], 1.0)


class WarningAndEndTests(EventLogTestCase):
    def test_warning_reasons_kept_distinct(self):
        with self.new_log() as log:
            self.write_full_run(log)
        reasons = [r["reason"] for r in read_events(log.path) if r["event_type"] == "warning_triggered"]
        self.assertEqual(reasons, ["first_seen_inside", "entered"])

    def test_unknown_reason_rejected(self):
        with self.new_log() as log:
            with self.assertRaises(ValueError):
                log.warning_triggered(snapshot(), frame_index=0, video_time=0.0, reason="predicted")
            with self.assertRaises(ValueError):
                log.track_ended(snapshot(), frame_index=0, video_time=0.0, first_seen_frame=0, first_seen_time=0.0,
                                last_seen_frame=0, last_seen_time=0.0, detections=1, end_reason="deleted")

    def test_track_ended_summarizes_track(self):
        clock = FakeClock()
        with self.new_log(clock) as log:
            self.write_full_run(log)
        records = read_events(log.path)
        by_type = {}
        for record in records:
            by_type.setdefault((record["event_type"], record.get("track_id")), record)
        ended = by_type[("track_ended", 2)]
        self.assertEqual(ended["end_reason"], "lost")
        self.assertEqual((ended["first_seen_frame"], ended["last_seen_frame"]), (0, 81))
        self.assertEqual(ended["last_seen_video_time_s"], 2.7)
        self.assertEqual(ended["detections"], 82)
        self.assertEqual(ended["warning_count"], 1)
        self.assertTrue(ended["warning_triggered"])
        # detected_at = when the track started; warning_triggered_at = its first warning.
        self.assertEqual(ended["detected_at"], by_type[("track_started", 2)]["recorded_at"])
        self.assertEqual(ended["warning_triggered_at"], by_type[("warning_triggered", 2)]["recorded_at"])
        self.assertEqual(by_type[("track_ended", 1)]["end_reason"], "video_end")

    def test_track_without_warning(self):
        with self.new_log() as log:
            log.track_started(snapshot(5, inside=False), frame_index=3, video_time=0.1, first_seen_frame=1)
            ended = log.track_ended(snapshot(5, inside=False), frame_index=30, video_time=1.0, first_seen_frame=1,
                                    first_seen_time=1 / 30, last_seen_frame=14, last_seen_time=14 / 30,
                                    detections=14, end_reason="lost")
        self.assertFalse(ended["warning_triggered"])
        self.assertIsNone(ended["warning_triggered_at"])
        self.assertEqual(ended["warning_count"], 0)


class CrossingRecordTests(EventLogTestCase):
    def test_crossing_after_a_warning_carries_lead_time_and_warning_time(self):
        with self.new_log() as log:
            warning = log.warning_triggered(snapshot(1), frame_index=12, video_time=0.4, reason="entered")
            crossing = log.crossing(snapshot(1, road=True), frame_index=30, video_time=1.0, reason="entered_road",
                                    warning_lead_s=0.6)
        self.assertEqual(crossing["event_type"], "crossing")
        self.assertEqual((crossing["reason"], crossing["warning_triggered"]), ("entered_road", True))
        self.assertEqual(crossing["warning_triggered_at"], warning["recorded_at"])
        self.assertEqual(crossing["warning_lead_s"], 0.6)
        self.assertEqual(crossing["detected_at"], crossing["recorded_at"])
        self.assertEqual(crossing["zone"]["in_road"], True)
        self.assertIn("warning 0.60 s earlier", crossing["notes"])
        self.assertEqual(log.counts["crossing"], 1)

    def test_crossing_without_a_warning(self):
        with self.new_log() as log:
            crossing = log.crossing(snapshot(2, road=True), frame_index=3, video_time=0.1,
                                    reason="first_seen_on_road", warning_lead_s=None)
        self.assertEqual((crossing["warning_triggered"], crossing["warning_triggered_at"], crossing["warning_lead_s"]),
                         (False, None, None))
        self.assertIn("no warning before it", crossing["notes"])

    def test_bad_reason_or_lead_time_rejected_and_not_written(self):
        with self.new_log() as log:
            with self.assertRaises(ValueError):
                log.crossing(snapshot(), frame_index=1, video_time=0.1, reason="jumped", warning_lead_s=None)
            with self.assertRaises(ValueError):
                log.crossing(snapshot(), frame_index=1, video_time=0.1, reason="entered_road", warning_lead_s=-1.0)
        self.assertEqual(read_events(log.path), [])


class DashboardCompatibilityTests(EventLogTestCase):
    def test_track_records_carry_dashboard_fields(self):
        fields = dashboard_detection_fields()
        self.assertIn("detected_at", fields)  # sanity check on the parser
        expected = set(fields) - {"id", "image_url", "status"}  # assigned by the database / not produced here
        with self.new_log() as log:
            self.write_full_run(log)
        for record in read_events(log.path):
            if record["event_type"] in ("track_started", "warning_triggered", "track_ended"):
                with self.subTest(event=record["event_type"]):
                    self.assertTrue(expected <= set(record), expected - set(record))
                    self.assertIsInstance(record["detected_at"], str)
                    self.assertIsInstance(record["animal_class"], str)
                    self.assertIsInstance(record["confidence"], float)
                    self.assertIsInstance(record["location_label"], str)
                    self.assertIsInstance(record["warning_triggered"], bool)
                    self.assertIsInstance(record["notes"], str)
                    self.assertTrue(record["warning_triggered_at"] is None or isinstance(record["warning_triggered_at"], str))


class IndependenceTests(unittest.TestCase):
    def test_does_not_load_detector_tracker_zones_warnings_or_opencv(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import event_log; "
            "print(sorted(m for m in ('torch', 'cv2', 'numpy', 'video_detector', 'tracker', 'zones', 'warnings_logic', 'settings')"
            " if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")

    def test_tests_do_not_write_to_project_events_folder(self):
        before = sorted(os.listdir(EVENTS_DIR)) if EVENTS_DIR.exists() else []
        with tempfile.TemporaryDirectory() as tmp:
            with EventLog(VIDEO, "x", events_dir=tmp) as log:
                log.run_finished(frames_processed=0, stopped_by_user=False)
        after = sorted(os.listdir(EVENTS_DIR)) if EVENTS_DIR.exists() else []
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
