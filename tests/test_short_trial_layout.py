from dataclasses import dataclass, replace
import unittest

from workspace.vision.tiles_runtime_v0_2.local_meld_trial import _short_row, _two_group_left
from workspace.vision.tiles_runtime_v0_2.local_dark_meld_probe import propose_local_meld_components


@dataclass(frozen=True)
class Face:
    region_candidate: str
    pixel_bbox: tuple
    gold_skin: bool = False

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

    def test_two_groups_require_one_current_left_face(self):
        left, *row = [f.to_dict() for f in layout(10, 2).components]
        draw = dict(region_candidate='draw_visual', pixel_bbox=(2600, 800, 100, 150))
        for valid in (row, row + [draw]):
            result = _two_group_left(valid, [left])
            self.assertEqual(result[:-1], valid)
            self.assertEqual(result[-1]['pixel_bbox'], left['pixel_bbox'])
        for invalid in (row[:-1], row[1:], row + [draw, draw],
                        row + [dict(draw, region_candidate='unknown')],
                        [*row[:-1], dict(row[-1], pixel_bbox=(400, 800, 100, 150))]):
            self.assertIs(_two_group_left(invalid, [left]), invalid)
        for proposals in ([], [dict(left, frame=2)], [dict(left, session='other')],
                          [left, dict(left, pixel_bbox=(650, 800, 98, 120))]):
            self.assertIs(_two_group_left(row, proposals), row)

    def test_single_lift_requires_aligned_draw_and_complete_groups(self):
        for count, groups in ((4, 4), (7, 3)):
            frame = layout(count, groups)
            draw = Face('draw_visual', (1450 + count*105 + 55, 800, 100, 150))
            def lifted(indices, y=777, extra=(draw,)):
                parts = list(frame.components)
                for index in indices:
                    x, _, w, h = parts[index].pixel_bbox
                    parts[index] = Face('hand', (x, y, w, h))
                return replace(frame, components=tuple(parts) + extra)
            for slot in (-1, -count):
                source = lifted([slot])
                result = _short_row(source)
                self.assertFalse(result.geometry_untrusted)
                self.assertEqual(result.components, source.components)
            for invalid in (lifted([-1], extra=()), lifted([-1, -2]), lifted([-1], 825),
                            lifted([-1], 740), lifted([-1], extra=(Face('draw_visual', (2700, 800, 100, 150)),))):
                self.assertTrue(_short_row(invalid).geometry_untrusted)

    def test_reversed_short_row_requires_real_faces_and_empty_draw_gap(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('requires numpy')
        from workspace.vision.tiles_runtime_v0_2.local_meld_trial import _reversed_short_row
        left = [Face('hand', (350*g + 100*i, 800, 98, 120))
                for g in range(3) for i in range(3)]
        hand = [Face('meld' if i else 'draw_visual', (1100+100*i, 800, 100, 150))
                for i in range(7)]
        gap = Face('meld', (1797, 800, 66, 150))
        draw = Face('meld', (1860, 800, 100, 150))
        raw = Frame(tuple([*left, *hand, gap, draw]),
                    ('meld_candidates_detected', 'dark_meld_gap_recovered'), False)
        visible = {c.pixel_bbox for c in raw.components if c is not gap}
        pixels = np.zeros((960, 2000, 3), dtype=np.uint8)
        for invalid in (visible | {gap.pixel_bbox}, visible - {hand[3].pixel_bbox}):
            self.assertIs(_reversed_short_row(raw, pixels, invalid), raw)
        pixels[850:900, 1820:1840] = 210
        self.assertIs(_reversed_short_row(raw, pixels, visible), raw)
        pixels.fill(0)
        result = _reversed_short_row(raw, pixels, visible)
        self.assertEqual([c.region_candidate for c in result.components],
                         ['meld']*9 + ['hand']*7 + ['draw_visual'])
        self.assertEqual({c.pixel_bbox for c in result.components}, visible)
        self.assertEqual(len(raw.components), 18)

    def test_lift_without_draw_needs_six_level_peers_and_clear_space(self):
        try:
            import numpy as np
        except ImportError:
            self.skipTest('requires numpy')
        pixels = np.zeros((1000, 2600, 3), dtype=np.uint8)
        def lifted(count, groups, slots):
            source = layout(count, groups)
            parts = list(source.components)
            for slot in slots:
                x, _, w, h = parts[slot].pixel_bbox
                parts[slot] = Face('hand', (x, 777, w, h))
            return replace(source, components=tuple(parts))
        for index in (-7, -4, -1):
            frame = lifted(7, 3, [index])
            result = _short_row(frame, pixels=pixels)
            self.assertFalse(result.geometry_untrusted)
            self.assertEqual(result.components, frame.components)
        for bad in (lifted(7, 3, [-1, -2]), lifted(4, 4, [-1]), lifted(7, 2, [-1])):
            self.assertIs(_short_row(bad, pixels=pixels), bad)
        self.assertIs(_short_row(frame, pixels=pixels[:, :2300]), frame)
        pixels[800:950, 2250:2350] = 205
        self.assertIs(_short_row(frame, pixels=pixels), frame)
        pixels[800:950, 2250:2350] = 85
        self.assertIs(_short_row(frame, pixels=pixels), frame)

    def test_stack_does_not_skip_dim_final_triplet(self):
        try:
            import cv2
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest('requires vision extras')
        from unittest.mock import patch
        from workspace.vision.tiles_runtime_v0_2 import dynamic_geometry as geom
        from workspace.vision.tiles_runtime_v0_2.local_meld_trial import detect_local_meld_trial

        def face(x, y, h, role):
            return geom.GeometryComponent((x, y, 100, h), (0., 0., .05, .1), role, .45, 1, 's')
        parts = [face(200, 800, 100, 'unknown')]
        parts.extend(face(x, 825, 100, 'meld') for x in
                     (450, 550, 650, 800, 900, 1000, 1150, 1250))
        parts.extend(face(1550 + 100*i, 825, 125, 'hand') for i in range(4))
        frame = geom.GeometryFrame(tuple(parts), True, Frame.issues, 1, 's')
        im = Image.new('RGB', (2000, 1000))
        draw = ImageDraw.Draw(im)
        draw.rectangle((100, 825, 399, 924), fill=(60, 120, 5))
        draw.rectangle((200, 800, 299, 907), fill='white')

        def check(boxes):
            with patch.object(geom, 'detect_dynamic_geometry', return_value=frame), patch.object(
                    geom, '_bright_boxes', return_value=boxes):
                return detect_local_meld_trial(im, frame=1, session='s')
        result = check([(1350, 825, 100, 100)])
        self.assertFalse(result.geometry_untrusted)
        self.assertEqual(sum(c.region_candidate == 'meld' for c in result.components), 13)
        for boxes in ([], [(1350, 825, 60, 100)], [(1390, 825, 100, 100)]):
            self.assertTrue(check(boxes).geometry_untrusted)
