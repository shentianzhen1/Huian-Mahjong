import unittest
from importlib.util import find_spec

from tests.test_live_opening_tracker import runtime_report
from tests.test_trial_gold_ink import fixture
from workspace.hint_alpha.runtime_pipeline import RuntimeAdvicePipeline


def isolated():
    report = fixture()
    report.update(session='runtime-live', stream_epoch=0, geometry_untrusted=True,
                  experimental_local_meld_geometry=True, isolated_upper_indicator=True,
                  reason='geometry_not_stable', geometry_issues=['no_trusted_frames'],
                  components=[])
    return report


class IsolatedIndicatorTests(unittest.TestCase):
    def read(self, report, trial=True):
        self.pipe = RuntimeAdvicePipeline(allow_unvalidated_hand_sources=trial)
        result = self.pipe.evaluate(report, captured=1., experimental=True)
        self.assertFalse(result.display_allowed)
        self.assertFalse(result.safe_for_executor)
        self.assertFalse(result.snapshot.hand_trusted)
        return result

    def test_only_indicator_survives_until_current_hand_read(self):
        result = self.read(isolated())
        self.assertEqual(result.snapshot.gold_tile, 'P9')
        self.assertFalse(result.opening_fact.state_tracker_ready)
        report = runtime_report(include_gold=False, frames=(4, 5, 6))
        later = self.pipe.evaluate(report, captured=1.4, experimental=True)
        self.assertEqual(later.snapshot.gold_tile, 'P9')
        self.assertTrue(later.display_allowed)
        self.pipe.reset()
        self.assertFalse(self.pipe.evaluate(report, captured=2., experimental=True).display_allowed)

    def test_no_cross_epoch_or_strict_carry(self):
        for epoch, trial in ((1, True), (0, False)):
            self.read(isolated())
            self.pipe.allow_unvalidated_hand_sources = trial
            result = self.pipe.evaluate(runtime_report(epoch=epoch, include_gold=False),
                                        captured=1.4, experimental=True)
            self.assertIsNone(result.snapshot.gold_tile)

    def test_reject_ambiguous_out_of_scope_or_disabled(self):
        self.assertIsNone(self.read(isolated(), False).snapshot.gold_tile)
        for patch in (dict(frames=[1, 1, 3]), dict(frames=[1, 2, 4]),
                      dict(geometry_issues=['sparse_source_burst']),
                      dict(isolated_upper_indicator=False), dict(components=[{}])):
            self.assertIsNone(self.read({**isolated(), **patch}).snapshot.gold_tile)
        report = isolated()
        report['gold_identity_observations'][0]['candidate_tile_id'] = 'P7'
        self.assertIsNone(self.read(report).snapshot.gold_tile)

    @unittest.skipUnless(find_spec('cv2') and find_spec('PIL'), 'requires vision dependencies')
    def test_only_stable_single_upper_box(self):
        from dataclasses import replace
        from workspace.vision.tiles_runtime_v0_2.dynamic_geometry import GeometryFrame, GeometryComponent
        from workspace.vision.tiles_runtime_v0_2.runtime_reader import _indicator_frames
        gold = GeometryComponent((100, 50, 40, 60), (.1, .1, .04, .12), 'gold', .9, 1, 's', True)
        frame = GeometryFrame((gold,), True, (), 1, 's')
        self.assertEqual(len(_indicator_frames([frame] * 3)), 3)
        for parts in ((), (gold, gold), (replace(gold, gold_skin=False),),
                      (replace(gold, normalized_bbox=(.1, .8, .04, .12)),),
                      (replace(gold, normalized_bbox=(.12, .1, .04, .12)),)):
            self.assertFalse(_indicator_frames([frame, frame, replace(frame, components=parts)]))
