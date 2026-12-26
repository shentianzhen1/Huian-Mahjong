from copy import deepcopy
from importlib.util import find_spec
import unittest

from tests.test_trial_gold_ink import fixture
from workspace.hint_alpha.gold_source_trial import trial_opened_gold_report


def shape_report(raw='P7', winner='P6'):
    report = fixture()
    for entry in report['components'] + report['gold_identity_observations']:
        del entry['trial_dot_ink']
        entry.update(candidate_tile_id=raw, trial_aligned_shape=dict(
            tile=winner, score=.99, second=.98, contrast=.98, rival=.84))
    return report


class ShapeTests(unittest.TestCase):
    def test_preserves_weak_ranking_and_needs_three_frames(self):
        report = shape_report()
        original = deepcopy(report)
        adapted, used = trial_opened_gold_report(report)
        self.assertEqual(used, ('P6',) * 3)
        self.assertEqual(adapted['components'][0]['original_candidate'], 'P7')
        self.assertEqual(report, original)
        report['gold_identity_observations'].pop()
        self.assertFalse(trial_opened_gold_report(report)[1])

    def test_conflict_needs_two_strong_dot_references(self):
        for raw, winner in (('M7', 'M3'), ('M7', 'P6'), ('P7', 'S6')):
            self.assertFalse(trial_opened_gold_report(shape_report(raw, winner))[1])
        for key in ('components', 'gold_identity_observations'):
            for patch in (dict(second=.95), dict(contrast=.90), dict(score=True),
                          dict(rival=.88), dict(score=float('nan'))):
                report = shape_report()
                report[key][0]['trial_aligned_shape'].update(patch)
                self.assertFalse(trial_opened_gold_report(report)[1])
            report = shape_report()
            report[key][0]['tile_confidence'] = .71
            self.assertFalse(trial_opened_gold_report(report)[1])

    def test_matching_rank_requires_contrast(self):
        for tile in ('P2', 'M7'):
            report = shape_report(tile, tile)
            for item in report['components'] + report['gold_identity_observations']:
                item['trial_aligned_shape']['second'] = 0.
            self.assertEqual(trial_opened_gold_report(report)[1], (tile,) * 3)
            report['components'][0]['trial_aligned_shape']['contrast'] = .90
            self.assertFalse(trial_opened_gold_report(report)[1])

    @unittest.skipUnless(find_spec('cv2') and find_spec('PIL'), 'requires vision extras')
    def test_stack_needs_both_backs_and_lower_strip(self):
        from PIL import Image, ImageDraw
        from workspace.vision.tiles_runtime_v0_2.dynamic_geometry import GeometryFrame, GeometryComponent
        from workspace.vision.tiles_runtime_v0_2.local_meld_trial import _backed_stack
        def face(x, y, h, role):
            return GeometryComponent((x, y, 100, h), (0., 0., .05, .1), role, .45, 1, 's')
        parts = [face(200, 800, 100, 'unknown')]
        parts.extend(face(450 + i*100, 825, 125, 'hand') for i in range(13))
        source = GeometryFrame(tuple(parts), False, (), 1, 's')
        im = Image.new('RGB', (2000, 1000))
        draw = ImageDraw.Draw(im)
        green = (60, 120, 5)
        draw.rectangle((100, 825, 399, 924), fill=green)
        self.assertIs(_backed_stack(source, im), source)
        draw.rectangle((200, 800, 299, 924), fill='white')
        self.assertIs(_backed_stack(source, im), source)
        draw.rectangle((200, 908, 299, 924), fill=green)
        result = _backed_stack(source, im)
        self.assertEqual(sum(c.region_candidate == 'meld' for c in result.components), 4)

        # Ten concealed faces plus an existing triplet still allow one stack.
        triplet = [face(450 + i*100, 825, 100, 'meld') for i in range(3)]
        def mixed(group):
            return GeometryFrame(tuple([parts[0], *group, *parts[4:]]), False, (), 1, 's')
        pair = mixed(triplet)
        recovered = _backed_stack(pair, im)
        self.assertEqual(sum(c.region_candidate == 'meld' for c in recovered.components), 7)
        self.assertEqual([c for c in recovered.components if c.region_candidate == 'hand'], parts[4:])
        for group in (triplet[:2], [*triplet[:2], face(720, 825, 100, 'meld')],
                      [face(700+i*100, 825, 100, 'meld') for i in range(3)]):
            invalid = mixed(group)
            self.assertIs(_backed_stack(invalid, im), invalid)
        draw.rectangle((200, 908, 299, 924), fill='white')
        self.assertIs(_backed_stack(pair, im), pair)
