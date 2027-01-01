import unittest
from types import SimpleNamespace

from workspace.hint_alpha.video_test import _recovery_burst, _short_hand_recheck


def blocked_row():
    regions = ["meld"] * 3 + ["hand"] * 13 + ["draw_visual"]
    return dict(display_allowed=False, geometry_untrusted=False,
                snapshot=dict(own_hand=[None] + ["M1"] * 3 + ["P2"] * 3 +
                              ["S3"] * 3 + ["M4"] * 3 + ["P5"],
                              hand_trusted=False, gold_trusted=True),
                diagnostics=dict(primary_advice_blocker="hand_identity"),
                hint=dict(issues=["hand_identity_unknown"]),
                identity_observations=dict(components=[dict(region_candidate=r) for r in regions]))


class ShortHandRecoveryTests(unittest.TestCase):
    def test_visible_meld_identity_and_stability_can_request_fresh_pixels(self):
        row = blocked_row()
        self.assertTrue(_short_hand_recheck(row))
        row["snapshot"]["own_hand"][0] = "M2"
        row["diagnostics"]["primary_advice_blocker"] = "stability"
        row["hint"]["issues"] = ["live_hand_meld_waiting_confirmation"]
        self.assertTrue(_short_hand_recheck(row))
        self.assertFalse(row["display_allowed"])
        self.assertFalse(row["snapshot"]["hand_trusted"])

    def test_no_repeat_or_overlap_with_draw_and_geometry_retries(self):
        row = blocked_row()
        for key in ("motion_recovery", "geometry_untrusted", "display_allowed"):
            self.assertFalse(_short_hand_recheck(dict(row, **{key: True})))
        row["snapshot"]["own_hand"][-1] = None
        self.assertFalse(_short_hand_recheck(row))
        row = blocked_row()
        row["identity_observations"]["components"] = row["identity_observations"]["components"][3:]
        self.assertFalse(_short_hand_recheck(row))

    def test_new_triplet_requires_visible_draw_throughout(self):
        samples = [(n, n / 60, object()) for n in (1, 2, 3)]

        def probe(missing):
            def detector(image, *, frame, session):
                regions = ["hand"] * 13 + ["meld"] * 3
                if frame != missing:
                    regions.append("draw_visual")
                return SimpleNamespace(geometry_untrusted=False, components=[
                    SimpleNamespace(region_candidate=r) for r in regions])
            return _recovery_burst(samples[:2], samples[-1], 0, detector, "test", {},
                                   require_draw=True)

        self.assertEqual(probe(None), tuple(samples))
        for frame in (1, 2, 3):
            self.assertIsNone(probe(frame))
