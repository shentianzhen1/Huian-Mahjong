"""Independent frame evidence with two concurrent identity reads."""
from concurrent.futures import ThreadPoolExecutor
import unittest
from unittest.mock import patch

try:
    import cv2
    import numpy as np
    from PIL import Image
except ImportError:
    cv2 = None

if cv2 is not None:
    from workspace.vision.tiles_runtime_v0_2 import runtime_reader as reader
    from workspace.vision.tiles_runtime_v0_2.dynamic_geometry import detect_dynamic_geometry
    from workspace.vision.tiles_v0_1.template_classifier import TemplateTileClassifier


@unittest.skipIf(cv2 is None, "optional Vision dependencies")
class LiveBurstGoldCacheTests(unittest.TestCase):
    def setUp(self):
        self.images = []
        for i in range(3):
            im = Image.new("RGB", (1000, 500), "#005060")
            for j in range(10):
                x = 80 + j*55
                im.paste("white", (x, 400, x+50, 475))
                im.paste("red", (x+10, 415, x+15+i, 450))
            im.paste("#ffda22", (45, 80, 95, 155))
            im.paste("black", (55, 100, 65+i, 125))
            self.images.append(im)
        self.geometry = {("live", i): detect_dynamic_geometry(im, frame=i, session="live")
                         for i, im in enumerate(self.images)}
        bank = {"P1": [np.arange(72*48, dtype=np.uint8).reshape(72, 48)]}
        self.resources = dict(classifier=TemplateTileClassifier(bank, {"concealed_identity": bank}),
                              covered=set(), covered_by_region={}, cross_session={}, gold_skin_covered=set())

    def read(self, index, cache):
        return reader.read_stable_frames(self.images, session="live", resources=self.resources,
            geometry_cache=self.geometry, gold_cache=cache, identity_frame_id=index)

    def test_concurrent_reads_match_uncached_and_do_not_share_mutable_results(self):
        expected = [self.read(index, None) for index in (None, 1)]
        cache = reader.BurstGoldCache()
        with patch.object(reader, "_classify_runtime_component",
                          wraps=reader._classify_runtime_component) as classify:
            with ThreadPoolExecutor(max_workers=2) as pool:
                actual = list(pool.map(lambda index: self.read(index, cache), (None, 1)))
            calls = [c.args[0] for c in classify.call_args_list]
            self.assertEqual(sorted(c.frame for c in calls if c.region_candidate == "gold"), [0, 1, 2])
            self.assertEqual(sum(c.region_candidate == "hand" for c in calls), 20)
        self.assertEqual(actual, expected)
        gold = next(c for c in actual[0]["components"] if c["region_candidate"] == "gold")
        gold["pixel_bbox"][0] = -1
        self.assertEqual(self.read(None, cache), expected[0])
        self.assertFalse(actual[0]["safe_for_executor"])

    def test_same_frame_number_with_new_pixels_is_not_a_cache_hit(self):
        cache = reader.BurstGoldCache()
        self.read(None, cache)
        self.images[1] = self.images[1].copy()
        self.images[1].paste("black", (50, 95, 75, 135))
        with patch.object(reader, "_classify_runtime_component",
                          wraps=reader._classify_runtime_component) as classify:
            self.read(None, cache)
            self.assertEqual([c.args[0].frame for c in classify.call_args_list
                              if c.args[0].region_candidate == "gold"], [1])

    def test_low_confidence_on_new_frame_stays_unknown(self):
        from types import SimpleNamespace
        self.resources.update(covered_by_region={"gold_identity": reader.STANDARD_CLASSES},
                              gold_skin_covered={"P1"})
        cache = reader.BurstGoldCache()
        predictions = [SimpleNamespace(tile_id="P1", confidence=c) for c in (.95, .81, .95)]
        with patch.object(self.resources["classifier"], "classify_gold_skin",
                          side_effect=predictions) as classify:
            for index in (None, 1):
                report = self.read(index, cache)
                votes = report["gold_identity_observations"]
                self.assertEqual([v["tile_id"] for v in votes], ["P1", "UNKNOWN", "P1"])
                self.assertEqual(votes[1]["identity_reason"], "below_confidence_threshold")
            self.assertEqual(classify.call_count, 3)
