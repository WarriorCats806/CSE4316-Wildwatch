"""Tests for src/overlay.py using synthetic frames. Run: .venv/Scripts/python.exe -m unittest discover -s tests -v"""

import subprocess
import sys
import unittest
from pathlib import Path

import numpy as np

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "src"))

import overlay  # noqa: E402
from overlay import (  # noqa: E402
    banner_text,
    draw_status,
    draw_track,
    draw_warning_banner,
    draw_zones,
    render_frame,
    status_text,
    track_label,
)
from tracker import IoUTracker  # noqa: E402
from warnings_logic import WarningEngine  # noqa: E402
from zones import box_in_zone  # noqa: E402

GREY = 100
# Road: bottom 40 % of the frame. Warning zone: bottom 60 %. The band y 0.4-0.6 is warning only.
ROAD = [(0.0, 0.6), (1.0, 0.6), (1.0, 1.0), (0.0, 1.0)]
WARNING = [(0.0, 0.4), (1.0, 0.4), (1.0, 1.0), (0.0, 1.0)]
RESOLUTIONS = [(440, 706), (1310, 738), (948, 448), (1228, 694), (64, 48)]
FORBIDDEN_CLAIMS = ("predict", "second", "ahead", "real-time", "realtime", "real time", "live")


def grey_frame(width=1000, height=500):
    return np.full((height, width, 3), GREY, dtype=np.uint8)


def changed(a, b):
    return np.any(a != b, axis=2)


class TextTests(unittest.TestCase):
    def test_track_label_format(self):
        self.assertEqual(track_label(3, "deer", 0.9134), "#3 deer 0.91")
        self.assertEqual(track_label(12, "domestic dog", 0.5), "#12 domestic dog 0.50")

    def test_banner_text(self):
        self.assertEqual(banner_text([1, 4]), "WARNING: WILDLIFE IN WARNING ZONE (#1, #4)")
        self.assertEqual(banner_text([]), "WARNING: WILDLIFE RECENTLY IN WARNING ZONE")

    def test_status_text_shows_processing_and_video_fps(self):
        lines = status_text(4.37, 30.0, 96, 3.2)
        self.assertEqual(lines[0], "Processing: 4.4 FPS (video 30 FPS)")
        self.assertEqual(lines[1], "Video   3.20 s  frame 96")
        self.assertEqual(lines[2], "Recorded video replay")
        self.assertEqual(status_text(None, None, 0, 0.0)[0], "Processing: --")

    def test_status_text_for_a_camera_feed(self):
        lines = status_text(1.26, None, 42, 33.25, live=True)
        self.assertEqual(lines, ["Processing: 1.3 FPS", "Running    33.2 s  frame 42", "Camera feed"])

    def test_no_prediction_or_real_time_claims(self):
        texts = [banner_text([1]), banner_text([]), *status_text(4.4, 30.0, 1, 0.1),
                 *status_text(1.0, None, 1, 0.1, live=True), "Road", "Warning zone"]
        for text in texts:
            for word in FORBIDDEN_CLAIMS:
                with self.subTest(text=text, word=word):
                    self.assertNotIn(word, text.lower())


class ZoneDrawingTests(unittest.TestCase):
    def setUp(self):
        self.frame = grey_frame()
        self.before = self.frame.copy()
        self.result = draw_zones(self.frame, ROAD, WARNING)

    def test_draws_in_place(self):
        self.assertIs(self.result, self.frame)

    def test_outside_both_zones_unchanged(self):
        self.assertTrue(np.array_equal(self.frame[50, 500], self.before[50, 500]))

    def test_zones_are_tinted_differently(self):
        warning_only = self.frame[250, 500].astype(int)  # y 0.5
        road_and_warning = self.frame[450, 500].astype(int)  # y 0.9
        self.assertFalse(np.array_equal(warning_only, [GREY] * 3))
        self.assertFalse(np.array_equal(road_and_warning, [GREY] * 3))
        self.assertFalse(np.array_equal(warning_only, road_and_warning))
        # Warning tint is orange (more red than blue in BGR); road adds blue.
        self.assertGreater(warning_only[2], warning_only[0])
        self.assertGreater(road_and_warning[0], warning_only[0])

    def test_tint_is_semi_transparent(self):
        # Every channel stays between the grey background and the zone colour.
        for (y, colours) in ((250, [overlay.WARNING_ZONE_COLOUR]), (450, [overlay.WARNING_ZONE_COLOUR, overlay.ROAD_COLOUR])):
            pixel = self.frame[y, 500].astype(int)
            for channel in range(3):
                low = min([GREY] + [c[channel] for c in colours])
                high = max([GREY] + [c[channel] for c in colours])
                self.assertTrue(low <= pixel[channel] <= high)
            self.assertLess(np.abs(pixel - GREY).max(), 60)  # light tint: animal detail survives

    def test_texture_survives_tint(self):
        # A striped "animal" inside the zone keeps its contrast after tinting.
        frame = grey_frame()
        frame[420:440, 400:600:4] = 0
        frame[420:440, 402:600:4] = 255
        draw_zones(frame, ROAD, WARNING)
        stripe = frame[430, 400:600].astype(int)  # (columns, BGR)
        contrast = (stripe.max(axis=0) - stripe.min(axis=0)).min()  # weakest channel, across columns
        self.assertGreater(contrast, 150)

    def test_outlines_and_labels_drawn(self):
        # Outlines are anti-aliased, so allow a small difference from the exact colour.
        def near(pixel, colour):
            return np.abs(pixel.astype(int) - np.array(colour)).max() <= 20

        self.assertTrue(near(self.frame[200, 500], overlay.WARNING_ZONE_COLOUR))  # top edge y=0.4
        self.assertTrue(near(self.frame[300, 500], overlay.ROAD_COLOUR))  # top edge y=0.6
        self.assertFalse(near(self.frame[250, 500], overlay.WARNING_ZONE_COLOUR))  # fill is much lighter
        label_area = changed(self.frame[150:200, 0:200], self.before[150:200, 0:200])
        self.assertTrue(label_area.any())


class TrackDrawingTests(unittest.TestCase):
    def test_box_label_and_anchor(self):
        frame = grey_frame()
        draw_track(frame, 3, "deer", 0.91, (400, 200, 500, 300), in_warning_zone=False)
        self.assertTrue(np.array_equal(frame[250, 400], overlay.TRACK_COLOUR))  # left edge
        self.assertTrue(np.array_equal(frame[299, 450], overlay.TRACK_COLOUR))  # anchor dot at bottom-centre
        self.assertTrue(np.array_equal(frame[250, 450], [GREY] * 3))  # box interior untouched
        label_band = frame[170:200, 400:520]
        self.assertTrue(np.any(np.all(label_band == overlay.TRACK_COLOUR, axis=2)))  # label background
        self.assertTrue(np.any(np.all(label_band == overlay.TEXT_COLOUR, axis=2)))  # label text

    def test_colour_shows_warning_zone_membership(self):
        frame = grey_frame()
        draw_track(frame, 1, "fox", 0.8, (100, 100, 200, 200), in_warning_zone=True)
        self.assertTrue(np.array_equal(frame[150, 100], overlay.TRACK_IN_ZONE_COLOUR))

    def test_label_below_box_at_top_of_frame(self):
        frame = grey_frame()
        draw_track(frame, 1, "deer", 0.9, (400, 0, 500, 60), in_warning_zone=False)
        below = frame[61:95, 400:520]
        self.assertTrue(np.any(np.all(below == overlay.TRACK_COLOUR, axis=2)))

    def test_label_stays_inside_frame_at_right_edge(self):
        frame = grey_frame()
        before = frame.copy()
        draw_track(frame, 123, "domestic dog", 0.77, (960, 200, 1000, 260), in_warning_zone=False)
        label_rows = changed(frame[150:200], before[150:200])
        self.assertTrue(label_rows[:, :960].any())  # label was shifted left to fit

    def test_box_at_bottom_edge(self):
        frame = grey_frame()
        draw_track(frame, 1, "deer", 0.9, (400, 400, 500, 500), in_warning_zone=True)  # y2 == height
        self.assertTrue(np.array_equal(frame[499, 450], overlay.TRACK_IN_ZONE_COLOUR))


class BannerAndStatusTests(unittest.TestCase):
    def test_banner_drawn_across_top(self):
        frame = grey_frame()
        draw_warning_banner(frame, [1])
        self.assertTrue(np.array_equal(frame[2, 990], overlay.BANNER_COLOUR))
        self.assertTrue(np.array_equal(frame[2, 5], overlay.BANNER_COLOUR))
        self.assertTrue(np.any(np.all(frame[:40] == overlay.TEXT_COLOUR, axis=2)))
        self.assertTrue(np.array_equal(frame[200, 500], [GREY] * 3))  # rest of frame untouched

    def test_banner_fits_narrow_frames(self):
        frame = grey_frame(440, 706)
        draw_warning_banner(frame, [1, 2, 3])
        text_columns = np.where(np.any(np.all(frame[:60] == overlay.TEXT_COLOUR, axis=2), axis=0))[0]
        self.assertLess(text_columns.max(), 440 - 2)

    def test_banner_is_small_part_of_frame(self):
        for width, height in RESOLUTIONS[:4]:
            with self.subTest(size=(width, height)):
                frame = grey_frame(width, height)
                draw_warning_banner(frame, [1])
                banner_rows = np.where(np.all(frame[:, width - 2] == overlay.BANNER_COLOUR, axis=1))[0]
                self.assertLess(banner_rows.max() + 1, 0.1 * height)

    def test_status_panel_bottom_left(self):
        frame = grey_frame()
        before = frame.copy()
        draw_status(frame, 4.4, 30.0, 10, 0.33)
        self.assertTrue(changed(frame[440:500, 0:100], before[440:500, 0:100]).any())
        self.assertTrue(np.array_equal(frame[10, 990], before[10, 990]))


class RenderFrameTests(unittest.TestCase):
    def run_pipeline(self, positions_by_frame, width=1000, height=500):
        """Use the real tracker, zone test and warning engine on synthetic detections."""
        tracker, engine = IoUTracker(), WarningEngine(cooldown_seconds=3.0, hold_seconds=1.0)
        results = []
        for i, boxes in enumerate(positions_by_frame):
            update = tracker.update([(b, "deer", 0.9) for b in boxes], i, i / 30)
            membership = {t.track_id: box_in_zone(t.box, WARNING, width, height) for t in update.visible}
            warning = engine.update(membership, i, i / 30)
            results.append((update, warning))
        return results

    def render(self, update, warning, width=1000, height=500):
        frame = grey_frame(width, height)
        return render_frame(
            frame, road=ROAD, warning_zone=WARNING, tracks=update.visible, tracks_inside=warning.tracks_inside,
            warning_active=warning.active, processing_fps=4.4, source_fps=30.0, frame_index=0, video_time=0.0,
        )

    def test_animal_outside_zone_no_banner(self):
        update, warning = self.run_pipeline([[(400, 50, 500, 150)]] * 5)[-1]  # feet at y 0.3
        frame = self.render(update, warning)
        self.assertFalse(warning.active)
        self.assertFalse(np.all(frame[2, 990] == overlay.BANNER_COLOUR))
        self.assertTrue(np.array_equal(frame[100, 400], overlay.TRACK_COLOUR))

    def test_animal_inside_zone_shows_banner_and_red_box(self):
        update, warning = self.run_pipeline([[(400, 150, 500, 250)]] * 5)[-1]  # feet at y 0.5
        frame = self.render(update, warning)
        self.assertTrue(warning.active)
        self.assertTrue(np.array_equal(frame[2, 990], overlay.BANNER_COLOUR))
        self.assertTrue(np.array_equal(frame[200, 400], overlay.TRACK_IN_ZONE_COLOUR))

    def test_hold_period_banner_after_animal_leaves_view(self):
        frames = [[(400, 150, 500, 250)]] * 5 + [[]] * 5
        update, warning = self.run_pipeline(frames)[-1]
        self.assertTrue(warning.active)
        self.assertEqual(warning.tracks_inside, [])
        frame = self.render(update, warning)
        self.assertTrue(np.array_equal(frame[2, 990], overlay.BANNER_COLOUR))

    def test_all_resolutions_render(self):
        for width, height in RESOLUTIONS:
            with self.subTest(size=(width, height)):
                box = (0.4 * width, 0.3 * height, 0.5 * width, 0.5 * height)
                update, warning = self.run_pipeline([[box]] * 5, width, height)[-1]
                frame = self.render(update, warning, width, height)
                self.assertEqual(frame.shape, (height, width, 3))
                self.assertEqual(frame.dtype, np.uint8)


class BlendTests(unittest.TestCase):
    def test_tints_inside_only_and_handles_off_frame_points(self):
        frame = np.full((100, 200, 3), 100, np.uint8)
        points = np.array([[-50, -50], [100, -50], [100, 50], [-50, 50]], np.int32)  # top-left quarter, part off-frame
        overlay._blend_polygon(frame, points, (0, 200, 255), 0.25)
        np.testing.assert_allclose(frame[10, 10], [75, 125, 139], atol=1)  # 0.75 * 100 + 0.25 * colour
        self.assertTrue((frame[60:, :] == 100).all() and (frame[:, 110:] == 100).all())

    def test_polygon_fully_outside_changes_nothing(self):
        frame = np.full((50, 50, 3), 7, np.uint8)
        overlay._blend_polygon(frame, np.array([[60, 60], [90, 60], [90, 90]], np.int32), (255, 255, 255), 0.5)
        self.assertTrue((frame == 7).all())


class IndependenceTests(unittest.TestCase):
    def test_does_not_load_detector_tracker_or_warning_logic(self):
        code = (
            "import sys; sys.path.insert(0, sys.argv[1]); import overlay; "
            "print(sorted(m for m in ('torch', 'video_detector', 'tracker', 'warnings_logic', 'event_log', 'settings', 'models')"
            " if m in sys.modules))"
        )
        result = subprocess.run(
            [sys.executable, "-c", code, str(PROJECT_ROOT / "src")], capture_output=True, text=True, check=True
        )
        self.assertEqual(result.stdout.strip(), "[]")


if __name__ == "__main__":
    unittest.main()
