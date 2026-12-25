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

    def test_default_excludes_gold_only_and_experimental_fields(self):
        from .labels import approved_labels

        root = Path(__file__).resolve().parents[3] / "dataset/tiles_runtime_v0_2"
        if not (root / "labels.jsonl").exists():
            self.skipTest("Runtime development labels unavailable")
        labels = approved_labels(root)
        expected = sum(not row.get("gold_skin_only") for row in labels)
        report = evaluate_template_dataset(
            root, template_scope="same_region", confidence_threshold=0.82,
        )
        self.assertEqual(report["total_approved_labels"], expected)
        for key in ("smooth_confirmation", "wide_rerank", "tolerate_shift"):
            self.assertNotIn(key, report)
        for row in report["predictions"]:
            self.assertNotIn("smooth_confidence", row)

    def test_template_exclusion_preserves_queries(self):
        from .evaluate_tiles import _group_key
        from .labels import approved_labels

        root = Path(__file__).resolve().parents[3] / "dataset/tiles_runtime_v0_2"
        if not (root / "labels.jsonl").exists():
            self.skipTest("Runtime development labels unavailable")
        labels = [r for r in approved_labels(root) if not r.get("gold_skin_only")]
        groups = sorted({_group_key(r) for r in labels})
        with self.assertRaisesRegex(ValueError, "Unknown template"):
            evaluate_template_dataset(root, excluded_template_groups=["bad-group"])
        with self.assertRaisesRegex(ValueError, "two remaining"):
            evaluate_template_dataset(root, excluded_template_groups=groups[1:])
        removed = groups[:2]
        result = evaluate_template_dataset(
            root, template_scope="same_region", excluded_template_groups=removed,
        )
        self.assertEqual(result["excluded_template_groups"], removed)
        self.assertEqual(result["excluded_template_labels"], sum(
            _group_key(r) in removed for r in labels
        ))
        rows = result["predictions"] + result["unscorable"]
        self.assertCountEqual([r["image"] for r in rows], [r["image"] for r in labels])
        for row in rows:
            tile = row.get("true_tile", row.get("tile_id"))
            eligible = any(
                _group_key(r) not in removed and _group_key(r) != row["group"]
                and r["region"] == row["region"] and r["tile_id"] == tile
                for r in labels
            )
            self.assertEqual(eligible, "predicted_tile" in row)
