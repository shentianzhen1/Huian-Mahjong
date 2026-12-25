from dataclasses import dataclass, replace
import unittest

from workspace.vision.tiles_runtime_v0_2.local_meld_trial import _split_row


@dataclass(frozen=True)
class Face:
    pixel_bbox: tuple
    region_candidate: str
    confidence: float = .45


@dataclass(frozen=True)
class Layout:
    components: tuple
    geometry_untrusted: bool = False
    issues: tuple = ()


def layout(scale=1):
    faces = []
    for i in range(16):
        x = 100 * i + 100 * (i >= 8) + 60 * (i == 15)
        region = 'hand' if i < 8 else 'draw_visual' if i == 8 else 'unknown'
        faces.append(Face(tuple(scale * v for v in (x, 800, 100, 140)), region))
    return Layout(tuple(faces) + (Face((30, 20, 50, 75), 'gold'),))


class SplitHandTests(unittest.TestCase):
    def test_retains_every_source_box_and_confidence(self):
        for scale in (1, 2):
            source = layout(scale)
            result = _split_row(source)
            self.assertEqual([c.region_candidate for c in result.components],
                             ['hand'] * 15 + ['draw_visual', 'gold'])
            self.assertEqual([(c.pixel_bbox, c.confidence) for c in result.components],
                             [(c.pixel_bbox, c.confidence) for c in source.components])
            self.assertIs(result.components[-1], source.components[-1])
            self.assertIs(_split_row(result), result)

    def test_uncertain_and_partial_rows_are_unchanged(self):
        row = layout()
        faces = row.components
        for invalid in (replace(row, geometry_untrusted=True), Layout(faces[1:]),
                        Layout(faces + (faces[0],))):
            self.assertIs(_split_row(invalid), invalid)
        for index, change in (
                (10, dict(region_candidate='meld')),
                (10, dict(pixel_bbox=faces[9].pixel_bbox)),
                (8, dict(pixel_bbox=(900, 750, 100, 140))),
                (15, dict(pixel_bbox=(1600, 800, 100, 140))),
                (12, dict(pixel_bbox=(1300, 800, 100, 110)))):
            invalid = Layout(faces[:index] + (replace(faces[index], **change),) + faces[index+1:])
            self.assertIs(_split_row(invalid), invalid)
