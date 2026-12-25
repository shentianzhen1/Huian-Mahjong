from importlib.util import find_spec
import unittest
from unittest.mock import patch

from tests import test_live_opening_tracker as fixtures
from workspace.hint_alpha.runtime_pipeline import evaluate_runtime_report


class ActionPromptPriorityTests(unittest.TestCase):
    @unittest.skipUnless(find_spec("PIL") and find_spec("cv2"), "requires Vision extras")
    def test_pair_needs_two_buttons_and_text(self):
        from PIL import Image, ImageDraw
        from workspace.vision.tiles_runtime_v0_2.runtime_reader import _red_action_pair
        image = Image.new("RGB", (1000, 474), (5, 80, 95))
        draw = ImageDraw.Draw(image)
        draw.ellipse((680, 288, 744, 352), fill=(205, 50, 55))
        draw.rectangle((708, 304, 716, 336), fill="white")
        self.assertFalse(_red_action_pair(image))
        draw.ellipse((776, 288, 840, 352), fill=(10, 90, 78))
        self.assertFalse(_red_action_pair(image))
        draw.rectangle((804, 304, 812, 336), fill="white")
        self.assertTrue(_red_action_pair(image))

    def test_only_current_prompt_replaces_discard_without_claiming_win(self):
        with patch.object(fixtures, "HAND", fixtures.HAND + ("P9",)):
            report = fixtures.runtime_report()
        for present in (False, True, False):
            report["red_action_pair"] = present
            result = evaluate_runtime_report(report, captured=2., experimental=True)
            self.assertTrue(result.display_allowed)
            self.assertFalse(result.safe_for_executor)
            self.assertEqual(bool(result.hint.best_discards), not present)
            if present:
                self.assertEqual(result.hint.phase, "ACTION_PROMPT")
                self.assertIsNone(result.hint.shanten)
                self.assertIn("red_action_pair_check_win", result.hint.issues)

    def test_prompt_does_not_unlock_untrusted_hand(self):
        report = fixtures.runtime_report(include_gold=False)
        report["red_action_pair"] = True
        result = evaluate_runtime_report(report, captured=2., experimental=True)
        self.assertFalse(result.display_allowed)
