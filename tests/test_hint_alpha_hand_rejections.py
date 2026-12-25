import unittest

from workspace.hint_alpha.video_test import summarize_hand_rejections


class HandRejectionSummaryTests(unittest.TestCase):
    def test_overlapping_reasons_and_distinct_slot_counts(self):
        low = dict(region_candidate="hand", tile_id="UNKNOWN",
                   identity_reason="low", candidate_tile_id="M8")
        rows = [{"identity_observations": {"components": [
            low, low, dict(low, region_candidate="draw_visual"),
            dict(low, identity_reason="missing", candidate_tile_id=None),
            dict(low, region_candidate="gold"), dict(low, tile_id="M8"),
        ]}}, {"identity_observations": {"components": [low]}}]
        result = summarize_hand_rejections(rows)
        self.assertEqual(result["reason_windows"], {"low": 2, "missing": 1})
        self.assertEqual(result["unknown_slots_per_window"], {"4": 1, "1": 1})
        self.assertIn({"reasons": ["low", "missing"], "windows": 1},
                      result["reason_combinations"])
        counts = result["unconfirmed_candidates"]
        self.assertEqual(len(counts), 3)
        self.assertIn(dict(region="hand", candidate="M8", reason="low",
                           slots=3, windows=2), counts)
        self.assertIn(dict(region="draw_visual", candidate="M8", reason="low",
                           slots=1, windows=1), counts)
        self.assertIn(dict(region="hand", candidate="UNKNOWN", reason="missing",
                           slots=1, windows=1), counts)

    def test_missing_boxes_are_not_resolved_windows(self):
        rows = [{}, {"identity_observations": {"components": [
            {"region_candidate": "hand", "tile_id": "P3"},
        ]}}]
        result = summarize_hand_rejections(rows)
        self.assertEqual(result["windows_without_hand_boxes"], 1)
        self.assertEqual(result["unknown_slots_per_window"], {"0": 1})
        self.assertFalse(result["reason_windows"])
        self.assertFalse(result["reason_combinations"])
        self.assertFalse(result["unconfirmed_candidates"])
