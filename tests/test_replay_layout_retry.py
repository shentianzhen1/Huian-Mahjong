from collections import deque
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch

from workspace.hint_alpha.video_test import _retry_layout, iter_video_samples
from tests.test_video_sampling_integrity import Capture


class LayoutRetryTests(unittest.TestCase):
    def test_extra_decodes_keep_original_endpoints_and_stop_at_range_end(self):
        capture = Capture()
        cv = SimpleNamespace(VideoCapture=lambda path: capture,
                             CAP_PROP_POS_FRAMES=1, CAP_PROP_POS_MSEC=2,
                             COLOR_BGR2RGB=3, cvtColor=lambda frame, mode: frame)
        pil = SimpleNamespace(Image=SimpleNamespace(fromarray=lambda value: value))
        nearby = deque(maxlen=2)
        close = deque(maxlen=2)
        with patch.dict(sys.modules, {"cv2": cv, "PIL": pil}), patch(
            "workspace.hint_alpha.video_test.probe_video",
            return_value={"fps": 60., "frame_count": 120, "duration_seconds": 2.},
        ):
            samples = iter_video_samples("fixture", start_seconds=.5, duration_seconds=.9,
                                         sample_interval_seconds=.2, retry_samples=nearby, close_samples=close)
            rows = [(idx, [f[0] for f in nearby], [f[0] for f in close]) for idx, _, _ in samples]
        self.assertEqual([idx for idx, _, _ in rows], [30, 42, 54, 66, 78])
        self.assertEqual(rows[2][1], [48, 51])
        self.assertEqual(rows[4][1], [72, 75])
        self.assertEqual(rows[2][2], [52, 53])
        self.assertEqual(rows[4][2], [76, 77])
        self.assertFalse(capture.seek_calls)
        self.assertTrue(capture.released)

    @staticmethod
    def sample(index, labels="hand"):
        return index, index / 60., labels

    @staticmethod
    def detector(image, *, frame, session):
        return SimpleNamespace(geometry_untrusted=image is None,
            components=[SimpleNamespace(region_candidate=r) for r in (image or "").split()])

    def setUp(self):
        self.burst = (self.sample(0), self.sample(12), self.sample(24, "hand draw_visual"))
        self.near = [self.sample(i, "hand draw_visual") for i in (18, 21)]

    def test_only_replace_with_three_matching_frames_and_same_endpoint(self):
        chosen = _retry_layout(self.burst, self.near, "x", self.detector, {})
        self.assertEqual([s[0] for s in chosen], [18, 21, 24])
        self.assertIs(chosen[-1], self.burst[-1])
        stable = (*self.burst[:2], self.sample(24))
        self.assertIs(_retry_layout(stable, self.near, "x", self.detector, {}), stable)

    def test_uncertain_or_stale_frames_do_not_replace_original(self):
        for bad in [self.sample(18), self.sample(18, None), self.sample(23, "hand draw_visual"),
                    self.sample(12, "hand draw_visual"), (18, float("nan"), "hand draw_visual")]:
            with self.subTest(bad=bad):
                self.assertIs(_retry_layout(self.burst, [bad, self.near[1]], "x",
                                            self.detector, {}), self.burst)
        for bad in [self.sample(24, None), self.sample(24, "hand unknown"),
                    self.sample(60, "hand draw_visual")]:
            burst = (*self.burst[:2], bad)
            self.assertIs(_retry_layout(burst, self.near, "x", self.detector, {}), burst)

    def test_last_three_source_frames_only_when_regular_retry_fails(self):
        close = [self.sample(i, "hand draw_visual") for i in (22, 23)]
        mixed = [self.sample(18), self.near[1]]
        def choose(near, samples):
            return _retry_layout(self.burst, near, "x", self.detector, {}, samples)
        self.assertEqual([s[0] for s in choose(mixed, close)], [22, 23, 24])
        self.assertEqual([s[0] for s in choose(self.near, close)], [18, 21, 24])
        for bad in (self.sample(22), self.sample(22, None), self.sample(21, "hand draw_visual"),
                    (22, float("nan"), "hand draw_visual"), (22, .4, "hand draw_visual")):
            self.assertIs(choose(mixed, [bad, close[1]]), self.burst)

    def test_stride_ten_shares_one_decode_but_keeps_three_distinct_frames(self):
        capture = Capture()
        cv = SimpleNamespace(VideoCapture=lambda path: capture, CAP_PROP_POS_MSEC=2,
                             COLOR_BGR2RGB=3, cvtColor=lambda frame, mode: frame)
        pil = SimpleNamespace(Image=SimpleNamespace(fromarray=lambda i:
            "hand draw_visual" if i >= 18 else "hand"))
        nearby, close = deque(maxlen=2), deque(maxlen=2)
        with patch.dict(sys.modules, {"cv2": cv, "PIL": pil}), patch(
            "workspace.hint_alpha.video_test.probe_video",
            return_value={"fps": 50., "frame_count": 21, "duration_seconds": .42},
        ), patch.object(capture, "get", lambda prop: capture.index * 20.):
            burst = tuple(iter_video_samples("fixture", sample_interval_seconds=.2,
                                             retry_samples=nearby, close_samples=close))
        self.assertEqual([s[0] for s in burst], [0, 10, 20])
        self.assertEqual([s[0] for s in nearby], [16, 18])
        self.assertEqual([s[0] for s in close], [18, 19])
        self.assertIs(nearby[-1], close[0])
        chosen = _retry_layout(burst, nearby, "x", self.detector, {}, close)
        self.assertEqual([s[0] for s in chosen], [18, 19, 20])
        duplicate = [close[0], (19, close[0][1], close[1][2])]
        self.assertIs(_retry_layout(burst, nearby, "x", self.detector, {}, duplicate), burst)

    def test_motion_recovery_only_uses_fresh_matching_source_frames(self):
        from workspace.hint_alpha.video_test import _recovery_burst
        a, b, c = [self.sample(i, 'hand '*7 + 'draw_visual') for i in (28, 29, 30)]
        def select(first=a, second=b, previous=.3):
            return _recovery_burst([first, second], c, previous, self.detector, 's', {})
        self.assertEqual(select(), (a, b, c))
        self.assertIsNone(select(previous=a[1]))
        self.assertIsNone(select(previous=0))
        self.assertIsNone(select(first=self.sample(27, a[2])))
        self.assertIsNone(select(second=(29, float('nan'), b[2])))
        for labels in (None, 'hand '*7, 'hand '*7 + 'unknown', 'hand '*6 + 'draw_visual'):
            self.assertIsNone(select(second=self.sample(29, labels)))

    def test_midpoint_decodes_are_opt_in_and_leave_regular_samples_unchanged(self):
        capture = Capture()
        cv = SimpleNamespace(VideoCapture=lambda path: capture, CAP_PROP_POS_MSEC=2,
                             COLOR_BGR2RGB=3, cvtColor=lambda frame, mode: frame)
        pil = SimpleNamespace(Image=SimpleNamespace(fromarray=lambda value: value))
        near, close = deque(maxlen=2), deque(maxlen=2)
        with patch.dict(sys.modules, {"cv2": cv, "PIL": pil}), patch(
            "workspace.hint_alpha.video_test.probe_video",
            return_value={"fps": 50., "frame_count": 41, "duration_seconds": .82},
        ):
            samples = iter_video_samples('fixture', sample_interval_seconds=.2,
                                         retry_samples=near, close_samples=close,
                                         recovery_requested=lambda: capture.index >= 20)
            rows = [(i, [f[0] for f in near], [f[0] for f in close]) for i, _, _ in samples]
        self.assertEqual([r[0] for r in rows], [0, 10, 20, 30, 40])
        self.assertEqual(rows[1][2], [])
        self.assertEqual(rows[3], (30, [16, 18], [28, 29]))
        self.assertEqual(rows[4], (40, [36, 38], [38, 39]))
