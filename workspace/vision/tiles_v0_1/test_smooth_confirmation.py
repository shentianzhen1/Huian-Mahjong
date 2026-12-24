"""Development regressions only. Never use these labels for blind promotion."""
from pathlib import Path
import unittest

from .evaluate_tiles import evaluate_template_dataset


class SmoothConfirmationTests(unittest.TestCase):
    def test_requires_holdout_and_wide_ranking(self):
        for scope, wide in [("all_regions", True), ("same_region", False)]:
            with self.assertRaisesRegex(ValueError, "same_region"):
                evaluate_template_dataset(
                    ".", template_scope=scope, wide_rerank=wide,
                    smooth_confirmation=True,
                )

    def test_paired_development_holdout(self):
        root = Path(__file__).resolve().parents[3] / "dataset/tiles_runtime_v0_2"
        if not (root / "labels.jsonl").exists():
            self.skipTest("Runtime development labels unavailable")
        options = dict(template_scope="same_region", wide_rerank=True,
                       confidence_threshold=0.82)
        base = evaluate_template_dataset(root, **options)
        experiment = evaluate_template_dataset(root, smooth_confirmation=True, **options)
        self.assertFalse(experiment["safe_for_executor"])
        self.assertEqual(base["unscorable"], experiment["unscorable"])
        self.assertGreater(experiment["accepted_labels"], base["accepted_labels"])
        self.assertEqual(len(base["predictions"]), len(experiment["predictions"]))
        for old, new in zip(base["predictions"], experiment["predictions"]):
            self.assertEqual(old["image"], new["image"])
            self.assertEqual(old["predicted_tile"], new["predicted_tile"])
            if old["confidence"] != new["confidence"]:
                self.assertLess(old["confidence"], 0.82)
                self.assertGreaterEqual(new["confidence"], 0.82)
                self.assertEqual(new["original_confidence"], old["confidence"])
                self.assertEqual(new["smooth_tile"], old["predicted_tile"])
                self.assertEqual(new["region"], "hand_region")
                self.assertNotRegex(new["predicted_tile"], r"^S[1-9]$")
                self.assertTrue(new["correct"])
