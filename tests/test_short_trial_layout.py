from dataclasses import dataclass, replace
import unittest

from workspace.vision.tiles_runtime_v0_2.local_meld_trial import _short_row
from workspace.vision.tiles_runtime_v0_2.local_dark_meld_probe import propose_local_meld_components


@dataclass(frozen=True)
class Face:
    region_candidate: str
    pixel_bbox: tuple

    def to_dict(self):
        return dict(region_candidate=self.region_candidate, pixel_bbox=self.pixel_bbox)


@dataclass(frozen=True)
class Frame:
    components: tuple
    issues: tuple = ('component_count_outside_reviewed_range', 'meld_candidates_detected')
    geometry_untrusted: bool = True


def layout(count, groups):
    faces = [Face('meld', (g * 350 + i * 100, 800, 98, 120))
             for g in range(groups) for i in range(3)]
    faces.extend(Face('hand', (1450 + i * 105, 800, 100, 150)) for i in range(count))
    return Frame(tuple(faces))


class ShortTrialTests(unittest.TestCase):
    def test_complete_groups_only_and_no_added_hand_faces(self):
        for count, groups in ((7, 3), (4, 4)):
            frame = layout(count, groups)
            for extra in ((), (Face('draw_visual', (2400, 800, 100, 150)),)):
                source = replace(frame, components=frame.components + extra)
                result = _short_row(source)
                self.assertFalse(result.geometry_untrusted)
                self.assertEqual(result.components, source.components)
                self.assertTrue(frame.geometry_untrusted)

    def test_no_acceptance_by_count_alone(self):
        frame = layout(7, 3)
        for invalid in (layout(7, 2), layout(4, 3), layout(6, 3),
                        replace(frame, components=frame.components[1:]),
                        replace(frame, issues=frame.issues + ('component_size_inconsistent',)),
                        replace(frame, components=frame.components + (Face('unknown', (1,2,3,4)),)),
                        replace(frame, components=frame.components[:-1] +
                                (Face('hand', (2400, 800, 100, 150)),))):
            self.assertTrue(_short_row(invalid).geometry_untrusted)

    def test_left_recovery_requires_current_frame_and_opt_in(self):
        left, middle, right = [f.to_dict() for f in layout(7, 3).components[:3]]
        seeds = [middle, right]
        self.assertIs(propose_local_meld_components(seeds, [left]), seeds)
        self.assertIs(propose_local_meld_components(
            seeds, [dict(left, frame=7)], include_left=True), seeds)
        self.assertEqual(len(propose_local_meld_components(seeds, [left], include_left=True)), 3)
