import unittest
from dataclasses import replace

try:
    import numpy as np
    from workspace.vision.tiles_runtime_v0_2.dynamic_geometry import (
        GeometryComponent, GeometryFrame, fuse_dynamic_geometry)
    from workspace.vision.tiles_runtime_v0_2.local_meld_trial import _flare_faces
except ModuleNotFoundError as exc:
    if exc.name not in {"numpy", "cv2", "PIL"}:
        raise
    raise unittest.SkipTest("Vision dependencies unavailable") from exc


class FlareFacesTests(unittest.TestCase):
    def setUp(self):
        def face(x, role):
            return GeometryComponent((x, 50, 20, 30), (), role, .76, 1, "test")
        self.frame = GeometryFrame(tuple(face(x, "meld") for x in (5, 25, 45)) +
                                   (face(145, "hand"),), False, (), 1, "test")
        self.image = np.zeros((100, 180, 3), dtype=np.uint8)
        self.image[35:52, 72:135] = 255
        for x in (72, 94, 116):
            self.image[50:80, x:x+19] = 220

    def test_requires_three_separate_lower_faces_and_keeps_original_pixels(self):
        before = self.image.copy()
        result = _flare_faces(self.frame, self.image)
        self.assertEqual([c.pixel_bbox[0] for c in result.components[-3:]], [72, 94, 116])
        self.assertEqual(result.components[:-3], self.frame.components)
        self.assertTrue(all(c.region_candidate == "meld" for c in result.components[-3:]))
        self.assertIs(_flare_faces(result, self.image), result)
        np.testing.assert_array_equal(before, self.image)

    def test_light_spill_does_not_join_the_two_melds(self):
        from workspace.vision.runtime_public_adapter import player_meld_snapshot_from_runtime
        self.image[60:65, 68:73] = 255
        result = _flare_faces(self.frame, self.image)
        self.assertEqual(result.components[-3].pixel_bbox[0], 72)
        report = result.to_dict()
        report.update(experimental_local_meld_geometry=True, concealed_tile_count=11,
                      frames=[1], session="test")
        for item in report["components"]:
            item["normalized_bbox"] = [n / scale for n, scale in
                                       zip(item["pixel_bbox"], (180, 100, 180, 100))]
        snapshot = player_meld_snapshot_from_runtime(report, timestamp_seconds=1.0)
        self.assertTrue(snapshot.trusted)
        self.assertEqual([group.tiles for group in snapshot.groups], [(None,) * 3] * 2)

    def test_ambiguous_group_boundary_keeps_original_frame(self):
        self.image[50:80, 69:73] = 255
        self.assertIs(_flare_faces(self.frame, self.image), self.frame)

    def test_incomplete_or_solid_bands_do_not_create_faces(self):
        for region in ((slice(52, 80), slice(94, 113)), (slice(35, 50), slice(None))):
            image = self.image.copy()
            image[region] = 0
            self.assertIs(_flare_faces(self.frame, image), self.frame)
        self.image[50:80, 72:135] = 255
        self.assertIs(_flare_faces(self.frame, self.image), self.frame)

    def test_untrusted_input_and_mixed_burst_stay_blocked(self):
        blocked = replace(self.frame, geometry_untrusted=True)
        self.assertIs(_flare_faces(blocked, self.image), blocked)
        result = _flare_faces(self.frame, self.image)
        self.assertTrue(fuse_dynamic_geometry(
            [self.frame, replace(result, frame=2), replace(result, frame=3)]).geometry_untrusted)
