"""Tests for src/crossings.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import subprocess
import sys
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import event_log  # noqa: E402
from crossings import CROSSING_REASONS, CrossingCounter, CrossingEvent  # noqa: E402


class CrossingCounterTests(unittest.TestCase):
    def setUp(self):
        self.counter = CrossingCounter()

    def test_entering_the_road_counts_once(self):
        self.assertEqual(self.counter.update({1: False}, 0, 0.0), [])
        self.assertEqual(self.counter.update({1: True}, 1, 0.5), [CrossingEvent(1, 1, 0.5, "entered_road")])
        self.assertEqual(self.counter.update({1: True}, 2, 1.0), [])  # staying on the road
        self.assertEqual(self.counter.update({1: False}, 3, 1.5), [])  # leaving...
        self.assertEqual(self.counter.update({1: True}, 4, 2.0), [])  # ...and coming back: not a new crossing
        self.assertEqual(self.counter.total, 1)
        self.assertTrue(self.counter.has_crossed(1))

    def test_first_seen_on_the_road(self):
        events = self.counter.update({7: True}, 5, 1.0)
        self.assertEqual(events, [CrossingEvent(7, 5, 1.0, "first_seen_on_road")])

    def test_each_animal_in_a_herd_counts(self):
        self.counter.update({1: False, 2: False, 3: False}, 0, 0.0)
        events = self.counter.update({3: True, 1: True, 2: False}, 1, 0.1)
        self.assertEqual([e.track_id for e in events], [1, 3])
        events = self.counter.update({1: True, 2: True, 3: True}, 2, 0.2)
        self.assertEqual([e.track_id for e in events], [2])
        self.assertEqual(self.counter.total, 3)

    def test_track_that_never_reaches_the_road(self):
        for frame in range(5):
            self.assertEqual(self.counter.update({1: False}, frame, frame * 0.1), [])
        self.assertEqual(self.counter.total, 0)

    def test_a_missing_frame_keeps_the_last_state(self):
        self.counter.update({1: False}, 0, 0.0)
        self.counter.update({}, 1, 0.1)  # track not visible this frame
        self.assertEqual(self.counter.update({1: True}, 2, 0.2)[0].reason, "entered_road")

    def test_forget_drops_state_and_total_is_kept(self):
        self.counter.update({1: True}, 0, 0.0)
        self.counter.forget([1])
        self.assertFalse(self.counter.has_crossed(1))
        self.assertEqual(self.counter.total, 1)

    def test_membership_must_be_boolean(self):
        with self.assertRaises(TypeError):
            self.counter.update({1: 1}, 0, 0.0)

    def test_reasons_match_the_event_log(self):
        self.assertEqual(CROSSING_REASONS, event_log.CROSSING_REASONS)

    def test_has_no_heavy_imports(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import crossings; "
                "print(sorted(m for m in ('cv2', 'torch', 'numpy') if m in sys.modules))")
        result = subprocess.run([sys.executable, "-c", code, str(PROJECT_ROOT / "src")],
                                capture_output=True, text=True, check=True)
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
