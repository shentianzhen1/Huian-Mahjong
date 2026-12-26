from copy import deepcopy
import unittest

from tests.test_live_opening_tracker import runtime_report
from workspace.hint_alpha.hand_source_trial import trial_hand_report
from workspace.hint_alpha.runtime_pipeline import evaluate_runtime_report


def fixture():
    report = runtime_report(gold='S4')
    report['all_concealed_tile_ids_trusted'] = False
    report['components'][-1]['tile_confidence'] = .98
    report['components'][0].update(
        tile_id='UNKNOWN', candidate_tile_id='S4', gold_skin=True,
        tile_confidence=.55, identity_reason='below_confidence_threshold',
        trial_concealed_ink=dict(tile='S4', score=.98, second=.94, rival=.74))
    return report


class MatchingGoldHandTests(unittest.TestCase):
    def test_trial_only_and_raw_score_preserved(self):
        report = fixture()
        original = deepcopy(report)
        adapted, tiles = trial_hand_report(report)
        self.assertEqual(tiles, ('S4',))
        self.assertEqual(adapted['components'][0]['original_template_score'], .55)
        for trial in (True, False):
            result = evaluate_runtime_report(report, captured=1., experimental=True,
                                             allow_unvalidated_hand_sources=trial)
            self.assertEqual(result.snapshot.hand_trusted, trial)
            self.assertFalse(result.safe_for_executor)
        self.assertEqual(report, original)

    def test_missing_conflicting_or_repeated_indicator_does_not_fill_slot(self):
        for update in (dict(frame=2), dict(tile_id='S5'), dict(tile_confidence=.81),
                       dict(identity_reason='below_confidence_threshold')):
            report = fixture()
            report['gold_identity_observations'][0].update(update)
            self.assertEqual(trial_hand_report(report)[1], ())
        report = fixture()
        report['components'].pop()
        self.assertFalse(trial_hand_report(report)[1])

    def test_no_weak_or_unrelated_substitutions(self):
        for update in (dict(frame=2), dict(candidate_tile_id='S5'), dict(gold_skin=False),
                       dict(tile_confidence=float('nan')), dict(region_candidate='meld')):
            report = fixture()
            report['components'][0].update(update)
            self.assertFalse(trial_hand_report(report)[1])
        for update in (dict(score=.94), dict(second=.81), dict(rival=.90), dict(tile='E')):
            report = fixture()
            report['components'][0]['trial_concealed_ink'].update(update)
            self.assertFalse(trial_hand_report(report)[1])
