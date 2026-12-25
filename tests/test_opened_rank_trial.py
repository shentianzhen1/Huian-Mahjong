import unittest
from types import SimpleNamespace
from unittest.mock import Mock
from importlib.util import find_spec

from tests.test_trial_gold_ink import fixture
from workspace.hint_alpha.gold_source_trial import trial_opened_gold_report
from workspace.vision.tiles_runtime_v0_2.opened_gold_references import OpenedGoldReferenceClassifier


def scaled(tile):
    report = fixture()
    for item in report['components'] + report['gold_identity_observations']:
        del item['trial_dot_ink']
        item.update(candidate_tile_id=tile, trial_scaled_ink=dict(
            tile=tile, score=.98, second=.91, rival=.75))
    return report


class OpenedRankTrialTests(unittest.TestCase):
    def test_scaled_only_for_matching_bamboo_and_honors(self):
        for tile in ('S4', 'S5', 'E'):
            changed, used = trial_opened_gold_report(scaled(tile))
            self.assertEqual(used, (tile,) * 3)
            self.assertEqual(changed['components'][0]['original_identity_reason'], 'trial_scaled_ink')
        for tile in ('P6', 'M7'):
            self.assertFalse(trial_opened_gold_report(scaled(tile))[1])

    def test_weak_mixed_or_forged_evidence_is_rejected(self):
        for change in (dict(score=.94), dict(second=.81), dict(rival=.91), dict(tile='S3')):
            report = scaled('S4')
            report['gold_identity_observations'][1]['trial_scaled_ink'].update(change)
            self.assertFalse(trial_opened_gold_report(report)[1])
        report = scaled('S4')
        report['components'][0].update(identity_reason='trial_scaled_ink', tile_confidence=.98)
        self.assertFalse(trial_opened_gold_report(report)[1])

    @unittest.skipUnless(find_spec('cv2') and find_spec('PIL'), 'requires vision dependencies')
    def test_rank_requires_represented_rival_and_strong_agreement(self):
        ordinary = Mock()
        original = SimpleNamespace(tile_id='M1', confidence=.3)
        ordinary.classify_gold_skin.return_value = original
        classifier = OpenedGoldReferenceClassifier(ordinary, ())
        classifier._scores = Mock(return_value=[('M1', .4), ('M4', .91), ('M6', .83)])
        classifier._rank_agrees = Mock(return_value=False)
        self.assertIs(classifier.classify_opened_gold(None), original)
        classifier._rank_agrees.return_value = True
        self.assertEqual(classifier.classify_opened_gold(None).tile_id, 'M4')
        original.tile_id = 'M9'
        self.assertIs(classifier.classify_opened_gold(None), original)
