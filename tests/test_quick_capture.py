"""Tests for QuickCapture helpers and live VisionEngine test-on-screen."""

import os
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image, ImageDraw

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from editors.quick_capture import (  # noqa: E402
    compute_click_offset,
    compute_drag_bounds,
    compute_pick_bounds,
    fit_overlay_to_screen,
    save_template_image,
    test_template_on_screen,
    to_logical_bounds,
)


class QuickCaptureTests(unittest.TestCase):
    def test_overlay_never_spills_past_a_smaller_display(self):
        # Monitor layout unknown -> capture falls back to 1920x1080 on a
        # 1366x768 display. That used to open an oversized window showing a
        # magnified corner of the screenshot.
        self.assertEqual(fit_overlay_to_screen((1920, 1080), (1366, 768)), (1365, 768))
        self.assertEqual(fit_overlay_to_screen((3840, 2160), (1920, 1080)), (1920, 1080))
        self.assertEqual(fit_overlay_to_screen((2560, 1440), (1280, 720)), (1280, 720))

    def test_overlay_keeps_a_capture_that_already_fits(self):
        self.assertEqual(fit_overlay_to_screen((1366, 768), (1920, 1080)), (1366, 768))
        self.assertEqual(fit_overlay_to_screen((1920, 1080), (1920, 1080)), (1920, 1080))

    def test_overlay_size_ignores_unusable_input(self):
        self.assertEqual(fit_overlay_to_screen((0, 0), (1920, 1080)), (0, 0))
        self.assertEqual(fit_overlay_to_screen((1920, 1080), (0, 0)), (1920, 1080))

    def test_picked_rect_maps_back_to_logical_pixels(self):
        # View was shrunk 2x; a 100x60 box on the view is 200x120 logical.
        self.assertEqual(to_logical_bounds((10, 20, 110, 80), (960, 540), (1920, 1080)),
                         (20, 40, 220, 160))
        # Unscaled view is the identity.
        self.assertEqual(to_logical_bounds((10, 20, 110, 80), (1920, 1080), (1920, 1080)),
                         (10, 20, 110, 80))
        # Always a valid, non-empty rect inside the capture.
        self.assertEqual(to_logical_bounds((500, 300, 500, 300), (1000, 600), (2000, 1200)),
                         (1000, 600, 1001, 601))
        self.assertEqual(to_logical_bounds((990, 590, 1000, 600), (1000, 600), (2000, 1200)),
                         (1980, 1180, 2000, 1200))

    def test_picked_rect_is_unchanged_when_sizes_are_unknown(self):
        self.assertEqual(to_logical_bounds((1, 2, 3, 4), (0, 0), (1920, 1080)), (1, 2, 3, 4))
    def test_compute_pick_bounds_clamps_to_screen_edges(self):
        self.assertEqual(compute_pick_bounds(5, 5, 40, 200, 100), (0, 0, 40, 40))
        self.assertEqual(compute_pick_bounds(195, 95, 40, 200, 100), (160, 60, 200, 100))

    def test_compute_drag_bounds_rejects_tiny_boxes(self):
        self.assertIsNone(compute_drag_bounds(10, 10, 12, 12, 200, 200))
        self.assertEqual(compute_drag_bounds(50, 40, 10, 15, 200, 200), (10, 15, 50, 40))

    def test_compute_click_offset_maps_thumbnail_to_template_center(self):
        self.assertEqual(compute_click_offset(50, 50, 100, 100, 40, 40), (0, 0))
        self.assertEqual(compute_click_offset(75, 25, 100, 100, 40, 40), (10, -10))

    def test_save_and_test_template_on_screen(self):
        with tempfile.TemporaryDirectory() as tmp:
            scene = Image.new("RGB", (320, 240), (20, 25, 35))
            draw = ImageDraw.Draw(scene)
            draw.rectangle((140, 90, 180, 130), fill=(240, 120, 30), outline=(255, 255, 255))
            tmpl = scene.crop((136, 86, 184, 134))

            saved = save_template_image(tmpl, templates_dir=tmp)
            self.assertTrue(os.path.isfile(os.path.join(tmp, os.path.basename(saved))))

            res = test_template_on_screen(
                saved,
                confidence=0.9,
                templates_dir=tmp,
                capture_provider=lambda _region: scene,
            )
            self.assertTrue(res.found)
            self.assertGreaterEqual(res.confidence, 0.99)
            self.assertEqual((res.x, res.y), (160, 110))
            self.assertGreater(res.elapsed_ms, 0.0)


if __name__ == "__main__":
    unittest.main()
