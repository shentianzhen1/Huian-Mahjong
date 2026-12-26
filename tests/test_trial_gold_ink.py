import unittest
from copy import deepcopy
from importlib.util import find_spec

from workspace.hint_alpha.gold_source_trial import trial_opened_gold_report


def fixture():
    ink = dict(tile='P9', score=.93, second=.90, rival=.76)
    item = dict(tile_id='UNKNOWN', candidate_tile_id='P9', tile_confidence=.21,
                identity_reason='below_confidence_threshold', trial_dot_ink=ink)
    return dict(frames=[1, 2, 3], geometry_untrusted=False,
                components=[dict(deepcopy(item), frame=3, region_candidate='gold')],
                gold_identity_observations=[dict(deepcopy(item), frame=f) for f in (1, 2, 3)])


class TrialInkTests(unittest.TestCase):
    def test_trial_preserves_raw_evidence(self):
        report = fixture()
        original = deepcopy(report)
        adapted, used = trial_opened_gold_report(report)
        self.assertEqual(used, ('P9',) * 3)
        self.assertEqual(adapted['components'][0]['tile_id'], 'P9')
        self.assertEqual(adapted['components'][0]['original_template_score'], .21)
        self.assertEqual(report, original)

    def test_each_frame_and_current_component_need_support(self):
        for key in ('components', 'gold_identity_observations'):
            for change in (dict(tile='P8'), dict(second=.81), dict(rival=.85),
                           dict(score=float('nan')), dict(score=True), dict(score=.87)):
                report = fixture()
                report[key][0]['trial_dot_ink'].update(change)
                self.assertEqual(trial_opened_gold_report(report)[1], ())
            report = fixture()
            report[key][0].update(identity_reason='trial_dot_ink', tile_confidence=.95)
            self.assertEqual(trial_opened_gold_report(report)[1], ())

    def test_repeated_frame_and_missing_evidence(self):
        report = fixture()
        report['gold_identity_observations'][0]['frame'] = 2
        self.assertEqual(trial_opened_gold_report(report)[1], ())
        report = fixture()
        del report['gold_identity_observations'][0]['trial_dot_ink']
        self.assertEqual(trial_opened_gold_report(report)[1], ())

    @unittest.skipUnless(find_spec('cv2') and find_spec('PIL'), 'requires vision dependencies')
    def test_missing_dot_classes_abstain(self):
        from workspace.vision.tiles_runtime_v0_2.opened_gold_references import OpenedGoldReferenceClassifier
        classifier = OpenedGoldReferenceClassifier(None, (), [('P9', None)])
        self.assertIsNone(classifier.trial_dot_ink(None, 'P9'))

    def test_weak_dot_requires_explicit_strong_honor_evidence_on_every_frame(self):
        report = fixture()
        for item in report['components'] + report['gold_identity_observations']:
            del item['trial_dot_ink']
            item['trial_scaled_ink'] = dict(tile='E', score=.99, second=.94,
                                            rival=.80, honor_recheck=True)
        original = deepcopy(report)
        result, used = trial_opened_gold_report(report)
        self.assertEqual(used, ('E',) * 3)
        self.assertEqual(result['components'][0]['original_candidate'], 'P9')
        self.assertEqual(result['components'][0]['original_template_score'], .21)
        self.assertEqual(original, report)
        for bad in (dict(honor_recheck=False), dict(score=.97), dict(second=.92),
                    dict(rival=.85), dict(tile='S1'), dict(tile='W'), dict(score=float('nan'))):
            changed = deepcopy(report)
            changed['gold_identity_observations'][1]['trial_scaled_ink'].update(bad)
            self.assertEqual(trial_opened_gold_report(changed)[1], ())
        for bad in (dict(tile_confidence=.35), dict(candidate_tile_id='M1'),
                    dict(trial_dot_ink={})):
            changed = deepcopy(report)
            changed['components'][0].update(bad)
            self.assertEqual(trial_opened_gold_report(changed)[1], ())
