import unittest

from workspace.hint_alpha.user_guidance import format_replay_context
from workspace.hint_alpha.video_test import _upper_overlay_at_hand_gap


class ReplayContextTests(unittest.TestCase):
    def test_context_is_optional_and_does_not_claim_a_win(self):
        self.assertEqual(format_replay_context({}), "")
        text = format_replay_context(dict(hand_identity_upper_overlay_windows=3,
                                          short_hand_recheck_windows=2,
                                          short_hand_recheck_discard_windows=1))
        self.assertIn("3 窗", text)
        self.assertIn("补采 2 窗", text)
        self.assertIn("1 窗有弃牌建议", text)
        self.assertNotIn("自摸", text)

    def test_only_blocked_hand_identity_can_be_annotated(self):
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("Pillow unavailable")
        image = Image.new("RGB", (1120, 516), "black")
        row = dict(display_allowed=False, diagnostics=dict(primary_advice_blocker="hand_identity"))
        image.paste((240, 150, 5), (500, 70, 510, 80))
        self.assertFalse(_upper_overlay_at_hand_gap(row, image))
        image.paste((240, 150, 5), (450, 60, 670, 160))
        self.assertTrue(_upper_overlay_at_hand_gap(row, image))
        self.assertFalse(_upper_overlay_at_hand_gap(dict(row, display_allowed=True), image))
        self.assertFalse(_upper_overlay_at_hand_gap(dict(row, diagnostics={}), image))
        self.assertFalse(_upper_overlay_at_hand_gap(row, None))
        self.assertEqual(row, dict(display_allowed=False,
                                   diagnostics=dict(primary_advice_blocker="hand_identity")))
