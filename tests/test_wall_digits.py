import unittest
from unittest.mock import Mock

try:
    import cv2
    import numpy as np
    from PIL import Image
except ImportError:
    cv2 = None


@unittest.skipUnless(cv2, "Vision dependencies required")
class WallDigitTests(unittest.TestCase):
    def field(self, digits):
        from workspace.vision.tiles_v0_1.wall_digits import _PATTERNS
        im = np.zeros((100, 129, 3), dtype=np.uint8)
        left = (129 - (len(digits) * 31 - 6)) // 2
        for char in digits:
            tile = np.array([[int(c) for c in row] for row in _PATTERNS[int(char)].split()], dtype=np.uint8)
            mask = cv2.resize(tile, (25, 42), interpolation=cv2.INTER_NEAREST)
            im[14:56, left:left+25][mask > 0] = (255, 239, 45)
            left += 31
        return Image.fromarray(im)

    def test_centered_wall_counts(self):
        from workspace.vision.tiles_v0_1.wall_digits import yellow_digits
        for digits in ("108", "107", "106", "99", "95", "87", "42", "31", "16"):
            self.assertEqual(yellow_digits(self.field(digits)), digits)

    def test_abstains_on_ambiguous_or_partial_color(self):
        from workspace.vision.tiles_v0_1.wall_digits import yellow_digits
        self.assertEqual(yellow_digits(self.field("1")), "")
        self.assertEqual(yellow_digits(self.field("09")), "")
        self.assertIsNone(yellow_digits(self.field("90").convert("L")))

    def test_ocr_only_for_hand_or_no_yellow_signal(self):
        from workspace.vision.tiles_v0_1.public_state_status import TesseractStatusReader
        frame = Image.new("RGB", (2796, 1290))
        backend = Mock(side_effect=["107", "1/8", "1/8", "1/8"])
        reader = TesseractStatusReader(backend)
        self.assertEqual(reader.read(frame).remaining_tiles, 107)
        frame.paste(self.field("108"), (1216, 991))
        read = reader.read(frame)
        self.assertEqual((read.remaining_tiles, read.hand_number), (108, 1))
        frame.paste(self.field("8"), (1216, 991))
        self.assertIsNone(reader.read(frame).remaining_tiles)
        self.assertEqual(backend.call_count, 4)


class WallSummaryTests(unittest.TestCase):
    def test_uses_independent_full_reads(self):
        from workspace.hint_alpha.video_test import summarize_video_test
        row = dict(sampled=True, read_scope="full_public", observation=dict(remaining_tiles=95))
        rows = [row, dict(row, sampled=False, reused=True), dict(row, read_scope="hand_only_retry"),
                dict(row, observation=dict(remaining_tiles=99, issues=["remaining_increased_inside_hand"])),
                dict(row, error="timeout")]
        stats = summarize_video_test([], rows, {"width": 2796, "height": 1290})["public_state"]
        self.assertEqual((stats["wall_confirmed"], stats["wall_samples"]), (1, 3))
