"""Tests for src/warnings_logic.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from settings import load_settings  # noqa: E402
from warnings_logic import WarningEngine  # noqa: E402

FPS = 30.0


def run(engine, frames, fps=FPS, start=0):
    """Feed per-frame ``{track_id: in_zone}`` dicts; return one WarningUpdate per frame."""
    return [engine.update(membership, start + i, (start + i) / fps) for i, membership in enumerate(frames)]


def event_frames(updates, track_id=None):
    return [e.frame_index for u in updates for e in u.events if track_id is None or e.track_id == track_id]


def path(*segments):
    """Build a single-track sequence from (in_zone, frame_count) segments; None = not visible."""
    frames = []
    for state, count in segments:
        frames += [{} if state is None else {1: state} for _ in range(count)]
    return frames


class EntryTests(unittest.TestCase):
    def test_entry_from_outside_triggers_one_warning(self):
        updates = run(WarningEngine(), path((False, 10), (True, 5)))
        self.assertEqual(event_frames(updates), [10])
        event = updates[10].events[0]
        self.assertEqual((event.track_id, event.frame_index, event.reason), (1, 10, "entered"))
        self.assertAlmostEqual(event.timestamp, 10 / FPS)

    def test_outside_only_never_warns(self):
        updates = run(WarningEngine(), path((False, 50)))
        self.assertEqual(event_frames(updates), [])
        self.assertFalse(any(u.active for u in updates))

    def test_first_seen_inside_warns_with_its_own_reason(self):
        updates = run(WarningEngine(), path((True, 5)))
        self.assertEqual(event_frames(updates), [0])
        self.assertEqual(updates[0].events[0].reason, "first_seen_inside")

    def test_remaining_inside_does_not_repeat(self):
        # 10 s inside, well past the 3 s cooldown: still only the entry warning.
        updates = run(WarningEngine(), path((False, 5), (True, 300)))
        self.assertEqual(event_frames(updates), [5])
        self.assertTrue(all(u.tracks_inside == [1] for u in updates[5:]))


class LeaveAndReentryTests(unittest.TestCase):
    def test_leaving_is_reported_as_exit_not_warning(self):
        updates = run(WarningEngine(), path((False, 5), (True, 5), (False, 5)))
        self.assertEqual(event_frames(updates), [5])
        self.assertEqual([i for i, u in enumerate(updates) if u.exits], [10])
        self.assertEqual(updates[10].exits, [1])

    def test_reentry_within_cooldown_is_suppressed(self):
        # Enter at frame 5 (0.167 s), leave, re-enter at frame 30 (1.0 s): within 3 s.
        updates = run(WarningEngine(cooldown_seconds=3.0), path((False, 5), (True, 10), (False, 15), (True, 10)))
        self.assertEqual(event_frames(updates), [5])
        self.assertEqual(updates[30].suppressed, [1])

    def test_reentry_after_cooldown_warns_again(self):
        # Enter at frame 5, re-enter at frame 120 (4.0 s): 3.83 s later, past the 3 s cooldown.
        updates = run(WarningEngine(cooldown_seconds=3.0), path((False, 5), (True, 10), (False, 105), (True, 10)))
        self.assertEqual(event_frames(updates), [5, 120])
        self.assertEqual(updates[120].events[0].reason, "entered")

    def test_cooldown_boundary_is_inclusive(self):
        # Warning at frame 0 (0 s); re-entry at exactly 3.0 s (frame 90) warns,
        # at frame 89 (2.967 s) it does not.
        engine_a = WarningEngine(cooldown_seconds=3.0)
        a = run(engine_a, path((True, 1), (False, 88), (True, 1)))
        self.assertEqual(event_frames(a), [0])
        engine_b = WarningEngine(cooldown_seconds=3.0)
        b = run(engine_b, path((True, 1), (False, 89), (True, 1)))
        self.assertEqual(event_frames(b), [0, 90])

    def test_cooldown_counts_from_last_warning_not_from_exit(self):
        # Warned at 0 s, stays inside until 5 s, leaves for 0.5 s, re-enters at 5.5 s.
        # 5.5 s since the warning > 3 s, so it warns even though it left only 0.5 s ago.
        updates = run(WarningEngine(cooldown_seconds=3.0), path((True, 150), (False, 15), (True, 5)))
        self.assertEqual(event_frames(updates), [0, 165])

    def test_suppressed_entry_does_not_restart_cooldown(self):
        # Warn at 0 s; suppressed re-entry at 1 s; re-entry at 3.33 s warns (measured from 0 s).
        updates = run(
            WarningEngine(cooldown_seconds=3.0),
            path((True, 10), (False, 20), (True, 10), (False, 60), (True, 5)),
        )
        self.assertEqual(event_frames(updates), [0, 100])
        self.assertEqual([i for i, u in enumerate(updates) if u.suppressed], [30])

    def test_zero_cooldown_warns_on_every_entry(self):
        updates = run(WarningEngine(cooldown_seconds=0.0), path((False, 2), (True, 2), (False, 2), (True, 2)))
        self.assertEqual(event_frames(updates), [2, 6])


class DetectionGapTests(unittest.TestCase):
    def test_gap_while_inside_does_not_create_new_entry(self):
        updates = run(WarningEngine(cooldown_seconds=0.0), path((False, 5), (True, 5), (None, 10), (True, 5)))
        self.assertEqual(event_frames(updates), [5])

    def test_gap_then_seen_outside_then_inside_is_a_new_entry(self):
        updates = run(
            WarningEngine(cooldown_seconds=0.0),
            path((False, 5), (True, 5), (None, 5), (False, 3), (True, 3)),
        )
        self.assertEqual(event_frames(updates), [5, 18])

    def test_forget_clears_state(self):
        engine = WarningEngine()
        run(engine, path((True, 3)))
        self.assertTrue(engine.is_inside(1))
        engine.forget([1])
        self.assertIsNone(engine.is_inside(1))


class MultipleAnimalTests(unittest.TestCase):
    def test_simultaneous_entries_each_warn(self):
        frames = [{1: False, 2: False, 3: False}] * 5 + [{1: True, 2: True, 3: False}] * 5
        updates = run(WarningEngine(), frames)
        self.assertEqual([(e.track_id, e.frame_index) for u in updates for e in u.events], [(1, 5), (2, 5)])
        self.assertEqual(updates[5].tracks_inside, [1, 2])

    def test_staggered_entries_and_independent_cooldowns(self):
        # Track 1 enters at frame 5 and bounces out and back in within its cooldown.
        # Track 2 enters at frame 20, during track 1's cooldown: it still gets its own warning.
        frames = []
        for f in range(60):
            t1 = 5 <= f < 15 or f >= 25
            t2 = f >= 20
            frames.append({1: t1, 2: t2})
        updates = run(WarningEngine(cooldown_seconds=3.0), frames)
        self.assertEqual(event_frames(updates, 1), [5])
        self.assertEqual(event_frames(updates, 2), [20])
        self.assertEqual(updates[25].suppressed, [1])

    def test_new_track_id_for_same_animal_warns_again(self):
        # The tracker gives a returning animal a new ID after a long gap; the engine treats
        # it as a new animal, so it is not covered by the old ID's cooldown.
        frames = [{1: True}] * 10 + [{}] * 20 + [{2: True}] * 5
        updates = run(WarningEngine(cooldown_seconds=3.0), frames)
        self.assertEqual([(e.track_id, e.frame_index) for u in updates for e in u.events], [(1, 0), (2, 30)])


class ActiveStateTests(unittest.TestCase):
    def test_active_while_inside_and_for_hold_time_after(self):
        # Inside frames 10-19; hold 1 s = 30 frames, so active through frame 49.
        updates = run(WarningEngine(hold_seconds=1.0), path((False, 10), (True, 10), (False, 40)))
        active = [i for i, u in enumerate(updates) if u.active]
        self.assertEqual(active, list(range(10, 50)))

    def test_zero_hold_means_active_only_while_inside(self):
        updates = run(WarningEngine(hold_seconds=0.0), path((False, 10), (True, 10), (False, 10)))
        self.assertEqual([i for i, u in enumerate(updates) if u.active], list(range(10, 20)))

    def test_active_is_separate_from_events(self):
        updates = run(WarningEngine(), path((False, 5), (True, 20)))
        self.assertEqual(sum(1 for u in updates if u.events), 1)
        self.assertEqual(sum(1 for u in updates if u.active), 20)

    def test_active_during_suppressed_reentry(self):
        # A re-entry inside the cooldown sends no event but the animal is in the zone,
        # so the banner must still show.
        updates = run(
            WarningEngine(cooldown_seconds=3.0, hold_seconds=0.0),
            path((False, 2), (True, 2), (False, 5), (True, 3)),
        )
        self.assertEqual(updates[9].events, [])
        self.assertEqual(updates[9].suppressed, [1])
        self.assertTrue(updates[9].active)

    def test_active_while_any_animal_inside(self):
        frames = [{1: True, 2: False}] * 10 + [{1: False, 2: True}] * 10 + [{1: False, 2: False}] * 10
        updates = run(WarningEngine(hold_seconds=0.0), frames)
        self.assertEqual([i for i, u in enumerate(updates) if u.active], list(range(0, 20)))

    def test_hold_runs_from_last_frame_seen_inside_when_track_disappears(self):
        # Animal inside, then not visible at all: the banner stays only for the hold time.
        updates = run(WarningEngine(hold_seconds=0.5), path((True, 10), (None, 30)))
        self.assertEqual([i for i, u in enumerate(updates) if u.active], list(range(0, 25)))


class VideoTimingTests(unittest.TestCase):
    def test_timing_never_reads_the_computer_clock(self):
        frames = path((False, 5), (True, 10), (False, 100), (True, 5))
        clock_error = AssertionError("computer clock used")
        with mock.patch.object(time, "time", side_effect=clock_error), \
                mock.patch.object(time, "perf_counter", side_effect=clock_error), \
                mock.patch.object(time, "monotonic", side_effect=clock_error):
            updates = run(WarningEngine(), frames)
        self.assertEqual(event_frames(updates), [5, 115])

    def test_same_video_time_gives_same_result_at_any_fps(self):
        # Same scenario in seconds: enter at 0.5 s, leave at 1 s, re-enter at 2 s and at 4 s.
        def scenario(fps):
            frames = []
            for f in range(int(5 * fps)):
                t = f / fps
                frames.append({1: 0.5 <= t < 1.0 or 2.0 <= t < 2.5 or t >= 4.0})
            updates = run(WarningEngine(cooldown_seconds=3.0, hold_seconds=1.0), frames, fps=fps)
            events = [round(e.timestamp, 6) for u in updates for e in u.events]
            active_seconds = sum(1 for u in updates if u.active) / fps
            return events, round(active_seconds, 1)

        self.assertEqual(scenario(10), scenario(30))
        self.assertEqual(scenario(30), scenario(60))
        self.assertEqual(scenario(30)[0], [0.5, 4.0])  # 2 s re-entry is inside the cooldown

    def test_frame_order_and_timestamps_validated(self):
        engine = WarningEngine()
        engine.update({}, 5, 1.0)
        with self.assertRaises(ValueError):
            engine.update({}, 5, 1.1)
        with self.assertRaises(ValueError):
            engine.update({}, 6, 0.9)

    def test_membership_must_be_boolean(self):
        with self.assertRaises(TypeError):
            WarningEngine().update({1: 1}, 0, 0.0)

    def test_invalid_settings_rejected(self):
        for kwargs in ({"cooldown_seconds": -1}, {"hold_seconds": -0.1}):
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    WarningEngine(**kwargs)

    def test_from_settings_uses_configured_values(self):
        settings = load_settings(PROJECT_ROOT / "config" / "simulated_wildlife_road3.json")
        engine = WarningEngine.from_settings(settings.warning)
        self.assertEqual(engine.cooldown_seconds, 3.0)
        self.assertEqual(engine.hold_seconds, 1.0)


class IndependenceTests(unittest.TestCase):
    def test_does_not_load_detector_tracker_zones_or_opencv(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import warnings_logic; "
            "print(sorted(m for m in ('torch', 'cv2', 'numpy', 'scipy', 'video_detector', 'tracker', 'zones', 'settings')"
            " if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
