import unittest
from collections import deque
from types import SimpleNamespace as NS
from unittest.mock import patch, Mock
import sys

from workspace.hint_alpha.video_test import (
    _layout_probe, _LayoutTriplet, _recovery_burst, iter_video_samples,
)


class LayoutProbeTests(unittest.TestCase):
    def test_only_isolated_draw_on_blocked_layout(self):
        row = dict(geometry_untrusted=True, geometry_issues=["layout_not_stable_across_frames"],
                   geometry_frame_diagnostics=[dict(region_counts=dict(hand=13, draw_visual=1))])
        self.assertEqual(_layout_probe([row]), "early")
        self.assertEqual(_layout_probe([dict(row, geometry_issues=["no_trusted_frames"])]), "late")
        for change in (dict(display_allowed=True), dict(motion_recovery=True),
                       dict(geometry_issues=["sparse_source_burst"]),
                       dict(geometry_frame_diagnostics=[]),
                       dict(geometry_frame_diagnostics=[dict(region_counts=dict(hand=13))])):
            self.assertIsNone(_layout_probe([dict(row, **change)]))
        self.assertIsNone(_layout_probe([]))

    def test_only_fresh_draw_in_all_three_frames(self):
        samples = [(n, n/60, None) for n in (4, 5, 6)]
        for missing in (4, 5, 6, None):
            def detect(image, *, frame, session):
                roles = ["hand"] * 13 + ([] if frame == missing else ["draw_visual"])
                return NS(geometry_untrusted=False, components=[NS(region_candidate=x) for x in roles])
            result = _recovery_burst(samples[:2], samples[2], 0, detect, "case", {}, require_draw=True)
            self.assertEqual(result is not None, missing is None)

    def test_probe_never_shifts_regular_or_nearby_samples(self):
        for mode, frames in (("early", [4, 5, 6]), ("late", [16, 17, 18]), (None, [])):
            cap = Mock()
            cap.grab.return_value = True
            cap.retrieve.return_value = (True, object())
            cap.get.return_value = 100
            cv2 = Mock()
            cv2.VideoCapture.return_value = cap
            near, close = deque(maxlen=2), deque(maxlen=2)
            with patch.dict(sys.modules, {"cv2": cv2, "PIL": NS(Image=Mock())}), patch(
                "workspace.hint_alpha.video_test.probe_video", return_value={"fps": 60, "frame_count": 25}
            ):
                samples = list(iter_video_samples(
                    "test.mp4", sample_interval_seconds=.2, retry_samples=near,
                    close_samples=close, layout_requested=lambda: mode))
            self.assertEqual([s[0] for s in samples if not isinstance(s, _LayoutTriplet)], [0, 12, 24])
            self.assertEqual([t[0] for s in samples if isinstance(s, _LayoutTriplet) for t in s], frames)
            self.assertEqual([s[0] for s in near], [18, 21])
            self.assertEqual([s[0] for s in close], [22, 23])
            cap.release.assert_called_once()
