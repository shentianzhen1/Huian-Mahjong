import unittest

from workspace.hint_alpha.replay_smoke import _primary_advice_blocker


class ReplaySlotDiagnosticsTests(unittest.TestCase):
    def test_resolved_gold_does_not_mask_another_unknown_face(self):
        gold = dict(region_candidate='hand', tile_id='UNKNOWN', candidate_tile_id='P6',
                    identity_reason='class_missing_real_gold_skin_example')
        draw = dict(region_candidate='draw_visual', tile_id='UNKNOWN')
        row = dict(hand_source_trial=True, hint=dict(issues=['hand_untrusted']),
                   identity_observations=dict(components=[dict(region_candidate='gold'), gold, draw]))
        for hand in ([None, 'P6'], ['P6'], [None, None], ['P5', None]):
            row['snapshot'] = dict(own_hand=hand)
            self.assertEqual(_primary_advice_blocker(row), 'concealed_gold_reference_missing')
        row['snapshot'] = dict(own_hand=['P6', None])
        self.assertEqual(_primary_advice_blocker(row), 'hand_identity')
        self.assertEqual(gold['tile_id'], 'UNKNOWN')

    def test_pending_ocr_preserves_independent_visual_diagnosis(self):
        row = dict(hand_boundary_pending=True, hint=dict(issues=['gold_untrusted']))
        self.assertEqual(_primary_advice_blocker(row), 'hand_boundary')
        self.assertEqual(_primary_advice_blocker(dict(row, geometry_untrusted=True, snapshot=dict(hand_trusted=False))), 'geometry')
        row['snapshot'] = dict(hand_trusted=False)
        row['hint'] = dict(issues=['hand_untrusted'])
        self.assertEqual(_primary_advice_blocker(row), 'hand_identity')
        row['hint'] = dict(issues=['basic_hand_number_unreadable', 'concealed_hand_count_invalid'])
        self.assertEqual(_primary_advice_blocker(row), 'concealed_hand_count')
