import unittest
from types import SimpleNamespace

from workspace.hint_alpha.video_test import _draw_recheck, _recovery_burst


class DrawRecheckTests(unittest.TestCase):
    def setUp(self):
        self.row = dict(display_allowed=False, geometry_untrusted=False,
                        diagnostics={"primary_advice_blocker": "hand_identity"},
                        snapshot={"own_hand": ["M1", "P3", "S4", "N", None]},
                        identity_observations={"components": [
                            {"region_candidate": x} for x in ["hand"] * 4 + ["draw_visual"]]})

    def test_requests_pixels_even_without_hand_number(self):
        self.assertTrue(_draw_recheck(self.row))
        self.assertTrue(_draw_recheck(dict(self.row, hand_boundary_pending=True)))
        self.assertFalse(self.row["display_allowed"])
        self.assertIsNone(self.row["snapshot"]["own_hand"][-1])

    def test_only_the_isolated_unknown_can_request_once(self):
        for change in (dict(motion_recovery=True), dict(display_allowed=True),
                       dict(geometry_untrusted=True), dict(identity_observations={}),
                       dict(snapshot={"own_hand": ["M1", None, "S4", "N", None]}),
                       dict(snapshot={"own_hand": ["M1", "P3", "S4", "N", "S7"]}),
                       dict(diagnostics={"primary_advice_blocker": "gold"})):
            with self.subTest(change=change):
                self.assertFalse(_draw_recheck(dict(self.row, **change)))

    def test_triplet_requires_fresh_stable_evidence(self):
        def detect(image, **kwargs):
            return SimpleNamespace(geometry_untrusted=False, components=[
                SimpleNamespace(region_candidate=r) for r in ["hand"] * 4 + ["draw_visual"]])
        samples = [(i, i / 60, None) for i in (10, 11, 12)]
        for previous, valid in [(0, True), (10 / 60, False), (-1, False)]:
            result = _recovery_burst(samples[:2], samples[-1], previous, detect, "test", {})
            self.assertEqual(bool(result), valid)
