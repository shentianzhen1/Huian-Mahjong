from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from workspace.hint_alpha.hand_source_trial import trial_hand_report
from workspace.vision.tiles_runtime_v0_2.opened_gold_references import OpenedGoldReferenceClassifier


class HighlightTests(unittest.TestCase):
    @unittest.skipUnless(find_spec('numpy') and find_spec('PIL'), 'requires vision extras')
    def test_selection_tint_and_same_winner_required(self):
        from PIL import Image
        ordinary = Mock()
        classifier = OpenedGoldReferenceClassifier(ordinary, ())
        orange = Image.new('RGB', (80, 100), (228, 112, 15))
        def score(image):
            return classifier.trial_highlight_score(image, 'P6', 'concealed_identity')
        self.assertIsNone(score(Image.new('RGB', orange.size, 'white')))
        ordinary.classify.assert_not_called()
        for tile, value in [('P5', .96), ('P6', .819), ('P6', float('nan'))]:
            ordinary.classify.return_value = SimpleNamespace(tile_id=tile, confidence=value)
            self.assertIsNone(score(orange))
        ordinary.classify.return_value = SimpleNamespace(tile_id='P6', confidence=.86)
        self.assertEqual(score(orange), .86)

    def test_raw_rejection_preserved_and_no_gold_or_draw_override(self):
        raw = dict(region_candidate='hand', gold_skin=False, identity_reason='below_confidence_threshold',
                   tile_id='UNKNOWN', candidate_tile_id='P6', tile_confidence=.80,
                   trial_highlight=dict(tile='P6', score=.87))
        result, used = trial_hand_report(dict(components=[raw]))
        self.assertEqual(used, ('P6',))
        self.assertEqual(raw['tile_id'], 'UNKNOWN')
        self.assertEqual(result['components'][0]['original_template_score'], .80)
        for change in [dict(gold_skin=True), dict(region_candidate='draw_visual'),
                       dict(identity_reason='category_has_missing_standard_class'),
                       dict(candidate_tile_id='P7'), dict(tile_confidence=float('nan')),
                       dict(trial_highlight=dict(tile='P6', score=.819))]:
            report = dict(components=[dict(raw, **change)])
            self.assertEqual(trial_hand_report(report), (report, ()))
