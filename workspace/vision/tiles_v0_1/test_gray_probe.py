import unittest
from pathlib import Path

from PIL import Image

from .evaluate_tiles import GrayHandProbe, evaluate_template_dataset
from .template_classifier import Classification


class GrayProbeTests(unittest.TestCase):
    def test_requires_sources_and_competitors(self):
        crop = Image.new("RGB", (48, 72), "white")
        for group in (None, "query", "only-one-class"):
            with self.assertRaises(ValueError):
                GrayHandProbe([(group, "S1", crop)], query_group="query")

    def test_candidate_agreement_and_fixed_threshold(self):
        a = Image.new("RGB", (48, 72), "white")
        a.paste("black", (10, 12, 24, 50))
        b = a.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
        probe = GrayHandProbe([("train", "S1", a), ("train", "M7", b)],
                              query_group="query")
        for crop, tile, score, expected in [
            (a, "S1", .72, True), (b, "S1", .72, False),
            (b, "M7", .72, False), (a, "S1", .82, False),
            (a, "S1", float("nan"), False),
        ]:
            result = probe.compare(crop, Classification(tile, score))
            self.assertEqual(result["additional_agreement"], expected)
            self.assertFalse(result["safe_for_runtime"])
        with self.assertRaisesRegex(ValueError, "0.82"):
            evaluate_template_dataset(".", template_scope="same_region",
                                      confidence_threshold=.81, gray_confirmation=True)

    def test_paired_held_out_predictions(self):
        root = Path(__file__).resolve().parents[3] / "dataset/tiles_runtime_v0_2"
        if not (root / "labels.jsonl").exists():
            self.skipTest("Development labels unavailable")
        options = dict(template_scope="same_region", confidence_threshold=.82,
                       wide_rerank=True, smooth_confirmation=True)
        base = evaluate_template_dataset(root, **options)
        trial = evaluate_template_dataset(root, **options, gray_confirmation=True)
        self.assertEqual(base["unscorable"], trial["unscorable"])
        self.assertEqual(len(base["predictions"]), len(trial["predictions"]))
        self.assertGreater(trial["accepted_labels"], base["accepted_labels"])
        for old, new in zip(base["predictions"], trial["predictions"]):
            self.assertEqual(old["image"], new["image"])
            self.assertEqual(old["predicted_tile"], new["predicted_tile"])
            if old["confidence"] != new["confidence"]:
                self.assertTrue(new["correct"])
                self.assertEqual(new["region"], "hand_region")
                self.assertEqual(new["gray_probe"]["original_score"], old["confidence"])
                self.assertLess(old["confidence"], .82)
                self.assertGreaterEqual(new["confidence"], .82)
