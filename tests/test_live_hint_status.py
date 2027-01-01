import queue
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from workspace.hint_alpha.live_guard import LiveAdviceGuard

try:
    from workspace.hint_alpha.app import HintAlphaApp
except ModuleNotFoundError as exc:
    if exc.name not in {"tkinter", "_tkinter", "PIL", "cv2", "numpy"}:
        raise
    raise unittest.SkipTest(f"Optional UI dependency unavailable: {exc.name}") from exc


class LiveHintStatusTests(unittest.TestCase):
    def setUp(self):
        self.view = SimpleNamespace(
            live_guard=LiveAdviceGuard(active=True, last_frame=10),
            evidence=Mock(session_id="s"), runtime_result_queue=queue.Queue(),
            capture_status=Mock(), runtime_status=Mock(), hint_latency=Mock(),
            blocked_detail=Mock(), hint_status=Mock(), simple_hint=Mock(), shanten_line=Mock())
        self.view.capture_status.get.return_value = "正在采集"

    def consume_late(self):
        self.view.runtime_result_queue.put(("ok", "s", 0, 7.5, {}))
        with patch("workspace.hint_alpha.app.time.monotonic", return_value=10):
            HintAlphaApp._consume_runtime_result(self.view)

    def render(self, text):
        self.view.hint_status.get.return_value = text
        HintAlphaApp._update_simple_hint(self.view)
        return (self.view.shanten_line.set.call_args.args[0],
                self.view.simple_hint.set.call_args.args[0])

    def test_late_first_result_explains_timeout_without_accepting_it(self):
        self.consume_late()
        self.assertIsNone(self.view.live_guard.last_result)
        self.assertTrue(self.view.live_guard.accepts(0, 9.9, 10))
        self.view.blocked_detail.get.return_value = self.view.blocked_detail.set.call_args.args[0]
        level, message = self.render(self.view.hint_status.set.call_args.args[0])
        self.assertEqual(level, "向听　—")
        self.assertIn("识别超时", message)
        self.assertIn("2.50 秒", message)
        self.assertIn("上限 2 秒", message)

    def test_late_result_preserves_newer_or_manual_hint(self):
        self.view.live_guard.last_result = 9.9
        self.consume_late()
        self.view.live_guard.last_result = None
        self.view.manual_active = True
        self.consume_late()
        self.view.hint_status.set.assert_not_called()
        self.view.blocked_detail.set.assert_not_called()
        self.view.hint_latency.set.assert_not_called()

    def test_pre_draw_explanation_keeps_numeric_level(self):
        for tiles in ((), (SimpleNamespace(tile="一筒", remaining=2),)):
            hint = SimpleNamespace(phase="PRE_DRAW", allowed=True, shanten=0,
                                   effective_tiles=tiles)
            level, message = self.render(HintAlphaApp._format_shanten_hint(hint))
            self.assertEqual(level, "当前　0 向听")
            self.assertIn("摸牌后再推荐弃牌", message)
