import hashlib
import json
from pathlib import Path
import unittest

from workspace.vision.tiles_v0_1.labels import approved_labels


ROOT = Path(__file__).resolve().parents[1]
VISION = ROOT / "references/vision"
PACK = VISION / "phase6_hand_support"
BASE = ROOT / "dataset/tiles_runtime_v0_2"


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


class Phase6HandSupportTests(unittest.TestCase):
    def test_reviewed_assets_are_separate_from_evaluation(self):
        # Exact five reviewed lines from the cited source, including crop hashes.
        self.assertEqual(
            hashlib.sha256((PACK / "labels.jsonl").read_text(encoding="utf-8").encode()).hexdigest(),
            "91de25c2281381891cbb39105ffc463a03d38faee6b4a990e53fc7a5f6d5a210",
        )
        lineage = VISION / "2026-10-01/concealed_template_match_lineage.development.json"
        intake = VISION / "2026-10-13/development_asset_intake_v0_1.json"
        groups = {s["source_sha256"]: s["match_group"]
                  for s in json.loads(lineage.read_text(encoding="utf-8"))["sources"]}
        groups.update({s["source_sha256"]: s["original_match_group"]
                       for s in json.loads(intake.read_text(encoding="utf-8"))["source_records"]})
        baseline = approved_labels(BASE)
        base_groups = {groups[r["sha256"]] for r in baseline}
        base_images = {digest(BASE / r["image"]) for r in baseline}
        rows = approved_labels(PACK)
        self.assertCountEqual([r["tile_id"] for r in rows], ["M2", "M6", "N", "P3", "P8"])
        self.assertEqual({groups[r["sha256"]] for r in rows},
                         {"reviewed_match_2026_09_19_eight_hand"})
        for row in rows:
            self.assertNotIn(groups[row["sha256"]], base_groups)
            self.assertEqual(row["region"], "hand_region")
            self.assertEqual(digest(PACK / row["image"]), row["asset_sha256"])
            self.assertNotIn(row["asset_sha256"], base_images)

    def test_inventory_is_not_new_evaluation_coverage(self):
        report = BASE / "validation/reports/phase6_tile_template_validation_v0_2.json"
        frozen = json.loads(report.read_text(encoding="utf-8"))
        baseline = approved_labels(BASE)
        self.assertEqual(len(frozen["predictions"]), 117)
        self.assertEqual(len(frozen["unscorable"]), 22)
        self.assertCountEqual([r["image"] for r in baseline],
                              [r["image"] for r in frozen["predictions"] + frozen["unscorable"]])
        support = {(r["region"], r["tile_id"]) for r in approved_labels(PACK)}
        missing = {(r["region"], r["tile_id"]) for r in frozen["unscorable"]}
        self.assertTrue(support.isdisjoint(missing))
        hand = {r["tile_id"] for r in baseline if r["region"] == "hand_region"}
        additions = {tile for _, tile in support}
        self.assertEqual(len(hand), 27)
        self.assertEqual(additions - hand, {"M2", "M6", "N"})
        self.assertEqual(additions - {r["tile_id"] for r in baseline}, {"M2"})
