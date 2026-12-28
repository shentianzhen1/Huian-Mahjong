"""Region-limited component scans must retain full-frame acceptance boundaries."""
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from PIL import Image
except ImportError:
    cv2 = None

if cv2 is not None:
    from workspace.vision.tiles_runtime_v0_2 import dynamic_geometry as geometry


@unittest.skipIf(cv2 is None, "optional Vision dependencies")
class GeometryScanBoundsTests(unittest.TestCase):
    def test_bottom_crossing_rejected_and_coordinates_preserved(self):
        frame = np.zeros((500, 1000, 3), np.uint8)
        frame[350:460, 60:110] = (0, 210, 255)
        frame[390:460, 180:230] = (0, 210, 255)
        expected = [(180, 390, 50, 70)]
        self.assertEqual(geometry._bright_boxes(frame), expected)
        self.assertEqual(geometry._gold_boxes(frame), expected)

    def test_upper_limits_keep_exact_edges_and_reject_clipped_art(self):
        for dx, dy in ((0, 0), (1, 0), (0, 1)):
            with self.subTest(dx=dx, dy=dy):
                frame = np.zeros((500, 1000, 3), np.uint8)
                frame[200:290+dy, 150:200+dx] = (0, 210, 255)
                expected = [] if dx or dy else [(150, 200, 50, 90)]
                self.assertEqual(geometry._upper_gold_boxes(frame), expected)

    def test_single_conversion_and_identical_rgb_rgba_results(self):
        image = Image.new("RGB", (1001, 501), "black")
        for i in range(10):
            x = 80 + 55*i
            image.paste("white", (x, 400, x+50, 475))
        with patch.object(cv2, "cvtColor", wraps=cv2.cvtColor) as convert:
            observation = geometry.detect_dynamic_geometry(image)
            self.assertEqual(convert.call_count, 1)
        self.assertTrue(observation.components)
        self.assertEqual(geometry.detect_dynamic_geometry(image.convert("RGBA")), observation)
