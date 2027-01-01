import unittest
from collections import deque
from unittest.mock import Mock, patch

try:
    from PIL import Image
    from workspace.hint_alpha.app import HintAlphaApp
    from workspace.hint_alpha.live_guard import LiveAdviceGuard
    from workspace.vision.tiles_runtime_v0_2.runtime_reader import read_stable_frames
except ModuleNotFoundError as exc:
    if exc.name not in {"tkinter", "_tkinter", "PIL", "cv2", "numpy"}:
        raise
    raise unittest.SkipTest(f"Optional vision dependency unavailable: {exc.name}") from exc


class FrameOwnershipTests(unittest.TestCase):
    def test_rgb_borrow_requires_opt_in_and_preserves_conversion(self):
        class DetectorReached(Exception):
            pass

        detector = Mock(side_effect=DetectorReached)
        resources = dict(covered=set(), covered_by_region={}, cross_session={},
                         gold_skin_covered=set(), classifier=None, geometry_detector=detector)
        for mode, options, borrowed in (("RGB", {}, False), ("RGB", {"immutable_rgb": True}, True),
                                        ("L", {"immutable_rgb": True}, False)):
            image = Image.new(mode, (4, 4), 42)
            with self.assertRaises(DetectorReached):
                read_stable_frames([image] * 3, resources=resources, **options)
            seen = detector.call_args.args[0]
            self.assertEqual(seen is image, borrowed)
            self.assertEqual(seen.mode, "RGB")
            self.assertEqual(seen.tobytes(), image.convert("RGB").tobytes())

    def test_live_workers_and_recorder_remain_isolated(self):
        view = Mock(last_rect=None, live_guard=LiveAdviceGuard(), auto_recorder=None,
                    runtime_frames=deque(maxlen=3), public_frames=deque(maxlen=3),
                    runtime_worker_thread=None, public_worker_thread=None,
                    last_runtime_started=0, last_public_started=0, public_busy=False,
                    public_disabled=False, runtime_busy=False, demo=False)
        view.health.inspect.return_value = {"black": False}
        view._schedule_runtime_read.return_value = None
        for n in range(1, 4):
            HintAlphaApp.accept(view, (None, n, n, n, (2, 2), bytes([n] * 12), None))
        self.assertIs(view.public_frames[-1], view.runtime_frames[-1][2])
        view.frame.putpixel((0, 0), (9, 9, 9))
        with patch("workspace.hint_alpha.app.threading.Thread") as worker:
            HintAlphaApp._schedule_runtime_read(view, 3)
            runtime = worker.call_args.kwargs["args"][0][-1][2]
            HintAlphaApp._schedule_public_read(view, 3)
            public = worker.call_args.kwargs["args"][0][-1]
        runtime.putpixel((0, 0), (8, 8, 8))
        self.assertEqual(public.getpixel((0, 0)), (3, 3, 3))
        public.putpixel((0, 0), (7, 7, 7))
        self.assertEqual(view.public_frames[-1].getpixel((0, 0)), (3, 3, 3))
