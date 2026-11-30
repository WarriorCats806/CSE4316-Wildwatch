"""Tests for src/tracker.py. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import copy
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

from settings import load_settings  # noqa: E402
from tracker import IoUTracker, iou  # noqa: E402

FPS = 30.0


def box(cx, cy, w=40, h=30):
    return (cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2)


def deer(cx, cy, conf=0.9, w=40, h=30):
    return (box(cx, cy, w, h), "deer", conf)


def run(tracker, frames, start=0):
    """Feed per-frame detection lists; return one snapshot of each TrackerUpdate per frame.

    Track objects are live and change on later updates, so each frame's tracks are copied
    to record their state at that frame.
    """
    results = []
    for i, dets in enumerate(frames):
        update = tracker.update(dets, start + i, (start + i) / FPS)
        results.append(
            SimpleNamespace(**{name: [copy.copy(t) for t in getattr(update, name)] for name in ("visible", "started", "ended")})
        )
    return results


def ids(update):
    return sorted(t.track_id for t in update.visible)


def centre_x(track):
    return (track.box[0] + track.box[2]) / 2


def x_of(update, track_id):
    """Centre x of a visible track in one update (None if not visible)."""
    for track in update.visible:
        if track.track_id == track_id:
            return centre_x(track)
    return None


class IoUFunctionTests(unittest.TestCase):
    def test_iou_values(self):
        self.assertEqual(iou((0, 0, 10, 10), (0, 0, 10, 10)), 1.0)
        self.assertEqual(iou((0, 0, 10, 10), (20, 20, 30, 30)), 0.0)
        self.assertEqual(iou((0, 0, 10, 10), (10, 0, 20, 10)), 0.0)  # touching edges
        self.assertAlmostEqual(iou((0, 0, 10, 10), (5, 0, 15, 10)), 50 / 150)


class SingleAnimalTests(unittest.TestCase):
    def test_steady_movement_keeps_one_id(self):
        updates = run(IoUTracker(), [[deer(100 + 5 * f, 200)] for f in range(30)])
        self.assertEqual([ids(u) for u in updates[:2]], [[], []])  # tentative until 3 hits
        self.assertTrue(all(ids(u) == [1] for u in updates[2:]))
        self.assertEqual([len(u.started) for u in updates].count(1), 1)
        self.assertEqual(updates[2].started[0].track_id, 1)

    def test_speeding_up_uses_velocity(self):
        # 10 px/frame, then 25 px/frame. At 25 px a 40 px box overlaps its previous position
        # by only IoU 0.23, below the 0.3 threshold; it keeps its ID only because the
        # tracker shifts the box by its learned velocity before matching.
        positions = [100 + 10 * f for f in range(6)] + [150 + 25 * f for f in range(1, 15)]
        updates = run(IoUTracker(), [[deer(x, 200)] for x in positions])
        self.assertTrue(all(ids(u) == [1] for u in updates[2:]))
        self.assertLess(iou(box(500, 200), box(525, 200)), 0.3)


class TwoAnimalTests(unittest.TestCase):
    def assertIdsFollowMotion(self, updates, left_id, right_id, first=2):
        """Track ``left_id`` moves right (x increases) and ``right_id`` moves left."""
        for prev, cur in zip(updates[first:], updates[first + 1:]):
            for track_id, sign in ((left_id, 1), (right_id, -1)):
                a, b = x_of(prev, track_id), x_of(cur, track_id)
                if a is not None and b is not None:
                    self.assertGreater(sign * (b - a), 0, f"track {track_id} reversed between frames")

    def test_two_animals_moving_simultaneously(self):
        frames = [[deer(100 + 4 * f, 150), deer(100 + 4 * f, 300)] for f in range(40)]
        updates = run(IoUTracker(), frames)
        self.assertTrue(all(ids(u) == [1, 2] for u in updates[2:]))
        top = {t.track_id: t.box[1] for t in updates[-1].visible}
        first_top = {t.track_id: t.box[1] for t in updates[2].visible}
        self.assertEqual(top.keys(), first_top.keys())
        for track_id in top:  # each ID stays on its own row
            self.assertEqual(top[track_id], first_top[track_id])

    def test_two_animals_approaching_and_stopping_side_by_side(self):
        frames = []
        for f in range(40):
            a = min(100 + 5 * f, 230)  # stops at 230
            b = max(400 - 5 * f, 255)  # stops at 255: boxes overlap by 15 px
            frames.append([deer(a, 200), deer(b, 200)])
        updates = run(IoUTracker(), frames)
        self.assertTrue(all(ids(u) == [1, 2] for u in updates[2:]))
        left_id = min(updates[2].visible, key=centre_x).track_id
        final_left = min(updates[-1].visible, key=centre_x).track_id
        self.assertEqual(left_id, final_left)

    def test_crossing_paths_head_on(self):
        # Same row, opposite directions, passing 4 px apart at frame 20. Just after passing,
        # each animal is nearer the other's last box than its own, so a tracker without
        # motion prediction would swap their IDs.
        frames = [[deer(98 + 10 * f, 200), deer(502 - 10 * f, 200)] for f in range(41)]
        updates = run(IoUTracker(), frames)
        self.assertTrue(all(ids(u) == [1, 2] for u in updates[2:]))
        left_id = min(updates[2].visible, key=centre_x).track_id
        right_id = max(updates[2].visible, key=centre_x).track_id
        self.assertIdsFollowMotion(updates, left_id, right_id)
        self.assertEqual(max(updates[-1].visible, key=centre_x).track_id, left_id)  # ended up on the right

    def test_crossing_paths_diagonally(self):
        # X-shaped paths: one moves down-right, the other up-left; they pass 4 px apart at
        # frame 20, close enough that matching without motion prediction would swap them.
        frames = [[deer(98 + 8 * f, 100 + 6 * f), deer(422 - 8 * f, 340 - 6 * f)] for f in range(41)]
        updates = run(IoUTracker(), frames)
        self.assertTrue(all(ids(u) == [1, 2] for u in updates[2:]))
        left_id = min(updates[2].visible, key=centre_x).track_id
        right_id = max(updates[2].visible, key=centre_x).track_id
        self.assertIdsFollowMotion(updates, left_id, right_id)

    def test_crossing_with_occlusion(self):
        # While crossing, the detector sees only one animal for 5 frames (one hides the other).
        frames = []
        for f in range(41):
            a, b = deer(100 + 10 * f, 200), deer(500 - 10 * f, 200)
            frames.append([a] if 18 <= f <= 22 else [a, b])
        updates = run(IoUTracker(), frames)
        self.assertEqual(ids(updates[-1]), [1, 2])
        self.assertEqual(max(t.track_id for u in updates for t in u.visible), 2)  # no new ID
        left_id = min(updates[2].visible, key=centre_x).track_id
        right_id = max(updates[2].visible, key=centre_x).track_id
        self.assertIdsFollowMotion(updates, left_id, right_id)


class ClassSeparationTests(unittest.TestCase):
    def test_different_classes_never_share_an_id(self):
        # A deer vanishes and a fox appears in exactly the same place next frame.
        frames = [[deer(200, 200)] for _ in range(10)] + [[(box(200, 200), "fox", 0.9)] for _ in range(10)]
        updates = run(IoUTracker(), frames)
        deer_ids = {t.track_id for u in updates for t in u.visible if t.class_name == "deer"}
        fox_ids = {t.track_id for u in updates for t in u.visible if t.class_name == "fox"}
        self.assertEqual(deer_ids, {1})
        self.assertEqual(fox_ids, {2})

    def test_overlapping_animals_of_different_classes(self):
        # A dog and a deer cross at the same spot; class matching keeps them apart.
        frames = [
            [(box(100 + 10 * f, 200), "domestic dog", 0.8), (box(500 - 10 * f, 200), "deer", 0.9)]
            for f in range(41)
        ]
        updates = run(IoUTracker(), frames)
        classes = {}
        for update in updates:
            for track in update.visible:
                classes.setdefault(track.track_id, set()).add(track.class_name)
        self.assertEqual(classes, {1: {"domestic dog"}, 2: {"deer"}})

    def test_class_aware_off_lets_classes_share(self):
        # Shows the setting does something: with class matching off the fox inherits ID 1.
        frames = [[deer(200, 200)] for _ in range(10)] + [[(box(200, 200), "fox", 0.9)] for _ in range(10)]
        updates = run(IoUTracker(class_aware=False), frames)
        self.assertEqual({t.track_id for u in updates for t in u.visible}, {1})
        self.assertEqual(updates[-1].visible[0].class_name, "fox")


class GapTests(unittest.TestCase):
    def gap_frames(self, gap, moving):
        before = [[deer(100 + (3 * f if moving else 0), 200)] for f in range(10)]
        hidden = [[] for _ in range(gap)]
        after = [[deer(100 + (3 * f if moving else 0), 200)] for f in range(10 + gap, 20 + gap)]
        return before + hidden + after

    def test_brief_gaps_keep_the_same_id(self):
        for gap in (1, 2, 5, 15):
            for moving in (False, True):
                with self.subTest(gap=gap, moving=moving):
                    updates = run(IoUTracker(), self.gap_frames(gap, moving))
                    seen = {t.track_id for u in updates for t in u.visible}
                    self.assertEqual(seen, {1})
                    self.assertEqual(sum(len(u.ended) for u in updates), 0)
                    self.assertTrue(all(ids(u) == [] for u in updates[10:10 + gap]))  # hidden while missing

    def test_gap_longer_than_timeout_gives_new_id(self):
        for gap in (16, 23, 60):
            with self.subTest(gap=gap):
                updates = run(IoUTracker(), self.gap_frames(gap, moving=False))
                ended = [(i, t) for i, u in enumerate(updates) for t in u.ended]
                self.assertEqual(len(ended), 1)
                frame, track = ended[0]
                self.assertEqual(track.track_id, 1)
                self.assertEqual(track.last_seen_frame, 9)
                self.assertEqual(frame, 9 + 16)  # ended on the 16th missed frame
                self.assertEqual(ids(updates[-1]), [2])

    def test_timeout_follows_setting(self):
        updates = run(IoUTracker(max_missed_frames=3), self.gap_frames(4, moving=False))
        self.assertEqual({t.track_id for u in updates for t in u.visible}, {1, 2})
        updates = run(IoUTracker(max_missed_frames=4), self.gap_frames(4, moving=False))
        self.assertEqual({t.track_id for u in updates for t in u.visible}, {1})


class FalseDetectionTests(unittest.TestCase):
    def test_one_frame_false_detection_gets_no_id(self):
        frames = [[] for _ in range(5)]
        frames[2] = [deer(300, 300, conf=0.4)]
        updates = run(IoUTracker(), frames)
        self.assertTrue(all(not u.visible and not u.started and not u.ended for u in updates))

    def test_two_frame_false_detection_gets_no_id(self):
        frames = [[], [deer(300, 300)], [deer(300, 300)], [], []]
        updates = run(IoUTracker(), frames)
        self.assertTrue(all(not u.visible for u in updates))

    def test_false_detection_does_not_use_up_an_id(self):
        frames = [[deer(300, 300)], [], []] + [[deer(100, 100)] for _ in range(5)]
        updates = run(IoUTracker(), frames)
        self.assertEqual({t.track_id for u in updates for t in u.visible}, {1})

    def test_false_detection_next_to_real_animal(self):
        frames = [[deer(100, 200)] for _ in range(10)]
        frames[5] = [deer(100, 200), deer(400, 400, conf=0.3)]
        updates = run(IoUTracker(), frames)
        self.assertEqual({t.track_id for u in updates for t in u.visible}, {1})


class TrackStateTests(unittest.TestCase):
    def test_track_keeps_box_class_confidence_times_and_history(self):
        frames = [[deer(100 + 5 * f, 200, conf=0.5 + 0.01 * f)] for f in range(10)]
        frames[6] = []  # one missed frame
        tracker = IoUTracker()
        updates = run(tracker, frames, start=30)  # video starts at frame 30 = 1.0 s
        track = updates[-1].visible[0]
        self.assertEqual(track.track_id, 1)
        self.assertEqual(track.class_name, "deer")
        self.assertEqual(track.box, box(100 + 5 * 9, 200))
        self.assertAlmostEqual(track.confidence, 0.59)
        self.assertEqual((track.first_seen_frame, track.last_seen_frame), (30, 39))
        self.assertAlmostEqual(track.first_seen_time, 1.0)
        self.assertAlmostEqual(track.last_seen_time, 39 / FPS)
        self.assertEqual(track.hits, 9)
        history_frames = [obs.frame_index for obs in track.history]
        self.assertEqual(history_frames, [30, 31, 32, 33, 34, 35, 37, 38, 39])  # 36 was missed
        self.assertEqual(track.history[0].box, box(100, 200))
        self.assertAlmostEqual(track.history[0].confidence, 0.5)
        self.assertAlmostEqual(track.velocity[0], 5.0)

    def test_history_length_is_bounded(self):
        updates = run(IoUTracker(history_length=5), [[deer(100 + f, 200)] for f in range(20)])
        history = updates[-1].visible[0].history
        self.assertEqual([obs.frame_index for obs in history], [15, 16, 17, 18, 19])

    def test_missing_track_stays_active_but_not_visible(self):
        tracker = IoUTracker()
        run(tracker, [[deer(100, 200)] for _ in range(5)])
        update = tracker.update([], 5, 5 / FPS)
        self.assertEqual(update.visible, [])
        self.assertEqual([t.track_id for t in tracker.active_tracks], [1])
        self.assertEqual(tracker.active_tracks[0].frames_missed(5), 1)


class IdUniquenessTests(unittest.TestCase):
    def test_ids_are_never_reused(self):
        # Five animals appear one after another, each leaving before the next arrives
        # in the same spot, which would invite reuse.
        frames = []
        for _ in range(5):
            frames += [[deer(200, 200)] for _ in range(10)] + [[] for _ in range(20)]
        tracker = IoUTracker()
        updates = run(tracker, frames)
        started = [t.track_id for u in updates for t in u.started]
        self.assertEqual(started, [1, 2, 3, 4, 5])
        tracker.finish()
        later = run(tracker, [[deer(200, 200)] for _ in range(5)], start=len(frames))
        self.assertEqual(later[-1].visible[0].track_id, 6)

    def test_finish_returns_remaining_tracks(self):
        tracker = IoUTracker()
        run(tracker, [[deer(100, 100), deer(300, 300)] for _ in range(5)])
        ended = tracker.finish()
        self.assertEqual(sorted(t.track_id for t in ended), [1, 2])
        self.assertEqual(tracker.active_tracks, [])


class InputAndSettingsTests(unittest.TestCase):
    def test_frame_index_must_increase(self):
        tracker = IoUTracker()
        tracker.update([], 5, 0.0)
        with self.assertRaises(ValueError):
            tracker.update([], 5, 0.0)
        with self.assertRaises(ValueError):
            tracker.update([], 4, 0.0)

    def test_invalid_box_rejected(self):
        with self.assertRaises(ValueError):
            IoUTracker().update([((10, 10, 5, 20), "deer", 0.9)], 0, 0.0)

    def test_invalid_parameters_rejected(self):
        for kwargs in ({"iou_threshold": 1.5}, {"max_missed_frames": -1}, {"min_hits": 0}, {"history_length": 0}):
            with self.subTest(**kwargs):
                with self.assertRaises(ValueError):
                    IoUTracker(**kwargs)

    def test_accepts_detector_output_format(self):
        # video_detector.detect_frame returns ((x1, y1, x2, y2) ints, class name, confidence).
        update = IoUTracker(min_hits=1).update([((164, 204, 268, 274), "deer", 0.9566)], 0, 0.0)
        self.assertEqual(update.visible[0].box, (164.0, 204.0, 268.0, 274.0))

    def test_from_settings_uses_configured_values(self):
        settings = load_settings(PROJECT_ROOT / "config" / "simulated_wildlife_road3.json")
        tracker = IoUTracker.from_settings(settings.tracker)
        self.assertEqual(tracker.max_missed_frames, 15)
        self.assertEqual(tracker.min_hits, 3)
        self.assertEqual(tracker.iou_threshold, 0.3)
        self.assertTrue(tracker.class_aware)


class IndependenceTests(unittest.TestCase):
    def test_tracker_does_not_load_detector_zones_or_warnings(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import tracker; "
            "print(sorted(m for m in ('torch', 'cv2', 'video_detector', 'zones', 'warnings_logic', 'settings', 'models')"
            " if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
