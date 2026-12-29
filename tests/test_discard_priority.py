import unittest
from types import SimpleNamespace as NS
from unittest.mock import patch

from workspace.hint_alpha.discard_priority import live_priority, priority_text, structural_efficiency
from workspace.hint_alpha.replay_advice import discard_text


class PriorityTests(unittest.TestCase):
    def setUp(self):
        self.hand = "S5 P4 P5 S1 S1 S2 M1 M3 M4 M6 M6 M7 M8 M8 R G M1".split()
        self.options = [(t, 2) for t in ("S1", "S2", "R", "G")]

    def test_prefer_types_keep_ties(self):
        result = priority_text(self.hand, "S5", [[], []], self.options)
        self.assertIn("并列 中、发", result)
        self.assertIn("9 种，最多 29 张", result)
        self.assertIn("备选 二条、一条", result)
        self.assertEqual(self.hand.count("S1"), 2)

    def test_ceiling_breaks_only_equal_type_counts(self):
        with patch("workspace.hint_alpha.discard_priority.structural_efficiency",
                   side_effect=[(2, ("M1",), 4), (2, ("P1", "P2"), 2), (2, ("P1", "P2"), 3)]):
            result = priority_text(self.hand, "S5", [[], []], self.options[:3])
        self.assertIn("优先打 中", result)
        self.assertIn("同种数", result)

    def test_missing_or_inconsistent_data_abstains(self):
        for gold, opts in [(None, self.options), ("S5", [("P9", 2)]), ("S5", [("S1", 0)])]:
            self.assertFalse(priority_text(self.hand, gold, [[], []], opts))

    def test_replay_live_agree_without_hand_number(self):
        snapshot = dict(own_hand=self.hand, gold_tile="S5", melds=[[], []], hand_trusted=True, gold_trusted=True)
        choices = [dict(discard=t, shanten=n) for t, n in self.options]
        hint = dict(phase="POST_DRAW", allowed=True, best_discards=choices)
        row = dict(snapshot=snapshot, hint=hint, display_allowed=True, basic_without_hand_number=True)
        advisory = NS(snapshot=NS(**snapshot), hint=NS(**hint), display_allowed=True)
        advisory.hint.best_discards = [NS(**c) for c in choices]
        self.assertEqual(discard_text(row), live_priority(advisory))
        advisory.hint.visible_remainders_used = True
        self.assertFalse(live_priority(advisory))
        advisory.display_allowed = False
        advisory.hint.visible_remainders_used = False
        self.assertFalse(live_priority(advisory))

    def test_discard_counts_as_visible(self):
        structural_efficiency.cache_clear()
        with patch("workspace.hint_alpha.discard_priority.analyze_effective_tiles") as analyze:
            structural_efficiency(tuple(self.hand), "S5", 0, "S1")
            self.assertEqual(analyze.call_args.kwargs["visible_tiles"], ("S1",))
            self.assertEqual(analyze.call_args.args[0].count("S1"), 1)
        structural_efficiency.cache_clear()
