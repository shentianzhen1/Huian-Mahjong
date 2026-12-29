import unittest
from workspace.hint_alpha.replay_advice import current_advice, advice_history, discard_text


class ReplayAdviceTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(display_allowed=True, source_seconds=[0.1, 0.4],
                        hint=dict(allowed=True, phase="POST_DRAW", best_discards=[
                            dict(discard="S1", shanten=0), dict(discard="R", shanten=0)]))

    def test_chinese_ties_without_hand_number(self):
        self.assertEqual(current_advice(self.row, 0.4), "0.40 秒  |  可打 一条、中  ·  打后 0 向听")

    def test_never_carry_candidates_into_other_states(self):
        for phase in ("POST_DRAW_COMPLETE", "ACTION_PROMPT", "PRE_DRAW", None):
            row = dict(self.row, hint=dict(self.row["hint"], phase=phase))
            self.assertNotIn("可打", current_advice(row, 2))
        for row in (dict(self.row, display_allowed=False), dict(self.row, possible_action_pair=True),
                    dict(self.row, hint=dict(self.row["hint"], allowed=False))):
            self.assertFalse(discard_text(row))
            self.assertIn("未生成", advice_history([row]))

    def test_group_only_adjacent_equal_hands(self):
        second = dict(self.row, source_seconds=[0.8])
        changed = dict(second, snapshot={"own_hand": ["P1"]})
        history = advice_history([self.row, second, {}, second, changed])
        self.assertIn("4 个采样窗口，合并为 3 段", history)
        self.assertIn("0.40–0.80 秒", history)
