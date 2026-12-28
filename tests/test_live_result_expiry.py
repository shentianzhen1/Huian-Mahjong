"""Fresh capture must survive an expired advisory without exposing old hints."""
from collections import deque
from pathlib import Path
import queue
from types import SimpleNamespace
from unittest import TestCase, skipIf
from unittest.mock import Mock, patch

from tests.test_live_opening_tracker import runtime_report
from workspace.hint_alpha.live_guard import LiveAdviceGuard
from workspace.hint_alpha.live_snapshot_stability import LiveSnapshotStability
from workspace.hint_alpha.runtime_pipeline import RuntimeAdvicePipeline

try:
    from workspace.hint_alpha.live_app import LiveHintAlphaApp
    from workspace.vision.tiles_v0_1.public_state import PublicStateObservation
except ImportError:
    LiveHintAlphaApp = None


@skipIf(LiveHintAlphaApp is None, 'optional UI/Vision dependencies unavailable')
class LiveResultExpiryTests(TestCase):
    def setUp(self):
        self.app = app = LiveHintAlphaApp.__new__(LiveHintAlphaApp)
        app.runtime_advice_pipeline = RuntimeAdvicePipeline(stability_tracker=LiveSnapshotStability())
        app._gold_hand_number = 2
        app.live_guard = LiveAdviceGuard(active=True, last_frame=12., last_sequence=7,
                                        last_result=10.)
        app.runtime_frames = deque([(7, 12., object())])
        app.public_frames = deque([object()])
        app.runtime_result_queue = queue.Queue()
        app.public_result_queue = queue.Queue()
        app.public_previous = object()
        app.public_view = None
        app.runtime_busy = app.public_busy = True
        app.evidence = Mock(session_id='runtime-live')
        app.source = {}
        app.last_runtime_event_key = ('old hint',)
        app.experimental_runtime_advisory = True
        app.demo = False
        app.session = None
        app.after = Mock()
        app._consume_public_result = Mock()
        app._consume_video_test_events = Mock()
        app._update_snapshot_view = Mock()
        app._refresh_health = Mock()
        for name in ('hint_status', 'hint_latency', 'runtime_status', 'turn_status',
                     'blocked_detail', 'table_hand_status', 'table_meld_status', 'capture_status'):
            setattr(app, name, Mock())
        for end, captured in ((3, 9.), (6, 10.)):
            result = app.runtime_advice_pipeline.evaluate(
                runtime_report(gold='S8', frames=(end-2, end-1, end)),
                captured=captured, experimental=True)
        self.assertTrue(result.display_allowed)
        self.clock = patch('time.monotonic', return_value=12.1)
        self.now = self.clock.start()
        self.addCleanup(self.clock.stop)

    def tick(self, now):
        self.now.return_value = now
        self.app.tick()

    def read(self, end, captured):
        self.app.live_guard.observe(end, captured)
        report = runtime_report(include_gold=False, frames=(end-2, end-1, end))
        self.app.runtime_result_queue.put(('ok', 'runtime-live', 0, captured, report))
        self.tick(captured + .1)

    def test_expiry_hides_hint_once_but_keeps_capture_gold_and_worker_queues(self):
        runtime_queue = self.app.runtime_result_queue
        public_queue = self.app.public_result_queue
        self.tick(12.1)
        self.assertEqual(self.app._gold_hand_number, 2)
        self.assertTrue(self.app.live_guard.active)
        self.assertEqual(self.app.live_guard.generation, 0)
        self.assertIs(self.app.runtime_result_queue, runtime_queue)
        self.assertIs(self.app.public_result_queue, public_queue)
        self.assertTrue(self.app.runtime_frames)
        self.assertTrue(self.app.public_frames)
        self.assertTrue(self.app.runtime_busy)
        self.app.runtime_status.set.assert_called_with(
            'Runtime Vision：识别结果已过期，等待当前画面'
        )
        self.assertIn('BLOCKED', self.app.hint_status.set.call_args.args[0])
        self.assertIn('暂无', self.app.hint_latency.set.call_args.args[0])
        marks = self.app.evidence.mark.call_count
        self.tick(12.2)
        self.assertEqual(self.app.evidence.mark.call_count, marks)
        self.read(9, 12.3)
        event = self.app.evidence.mark.call_args.args[1]
        self.assertFalse(event['display_allowed'])
        self.assertIn('live_hand_meld_waiting_confirmation', event['issues'])
        self.read(12, 12.5)
        event = self.app.evidence.mark.call_args.args[1]
        self.assertTrue(event['display_allowed'])
        self.assertEqual(event['gold_tile'], 'S8')

    def test_actual_capture_gap_clears_gold_and_rejects_old_queue(self):
        self.app.runtime_advice_pipeline.select_manual_gold('M4',
            source_session='runtime-live', stream_epoch=0)
        old_queue = self.app.runtime_result_queue
        self.tick(14.1)
        self.assertIsNone(self.app._gold_hand_number)
        self.assertFalse(self.app.live_guard.active)
        self.assertEqual(self.app.live_guard.generation, 1)
        self.assertIsNone(self.app.runtime_advice_pipeline.manual_gold)
        self.assertIsNot(self.app.runtime_result_queue, old_queue)
        old_queue.put(('ok', 'runtime-live', 0, 12., runtime_report(gold='S8')))
        self.assertTrue(self.app.runtime_result_queue.empty())

    def test_same_runtime_error_is_logged_again_only_after_capture_reset(self):
        app = self.app
        app.live_guard.last_result = None

        def read_error(sequence, captured):
            app.live_guard.observe(sequence, captured)
            app.runtime_result_queue.put((
                'error', 'runtime-live', app.live_guard.generation, captured, 'read failed'
            ))
            self.tick(captured + .1)

        read_error(8, 12.1)
        read_error(9, 12.2)
        self.assertEqual(app.evidence.mark.call_count, 1)
        self.tick(14.3)
        app.runtime_status.set.assert_called_with('Runtime Vision：等待当前画面')
        read_error(10, 14.4)
        self.assertEqual([call.args[0] for call in app.evidence.mark.call_args_list],
                         ['RUNTIME_VISION_ERROR', 'RUNTIME_VISION_ERROR'])

    def test_manual_gold_survives_hint_expiry_but_needs_fresh_hand_confirmation(self):
        self.app.runtime_advice_pipeline.select_manual_gold('M4',
            source_session='runtime-live', stream_epoch=0)
        self.tick(12.1)
        self.assertEqual(self.app.runtime_advice_pipeline.manual_gold.tile_id, 'M4')
        self.read(9, 12.3)
        self.assertFalse(self.app.evidence.mark.call_args.args[1]['display_allowed'])
        self.read(12, 12.5)
        event = self.app.evidence.mark.call_args.args[1]
        self.assertTrue(event['display_allowed'])
        self.assertEqual(event['gold_tile'], 'M4')

    def test_stale_queued_result_cannot_restore_expired_hint(self):
        report = runtime_report(frames=(3, 4, 5))
        report['runtime_elapsed_seconds'] = 1.8
        self.app.runtime_result_queue.put(('ok', 'runtime-live', 0, 10., report))
        self.tick(12.1)
        self.app._update_snapshot_view.assert_not_called()
        self.assertIn('BLOCKED', self.app.hint_status.set.call_args.args[0])
        diagnostic = self.app.runtime_status.set.call_args.args[0]
        self.assertIn('结果超时，已丢弃', diagnostic)
        self.assertIn('牌面计算 1800 毫秒；采集到界面接收 2100 毫秒', diagnostic)
        event, payload = self.app.evidence.mark.call_args.args
        self.assertEqual(event, 'RUNTIME_RESULT_TOO_OLD')
        self.assertAlmostEqual(payload['capture_age_seconds'], 2.1)
        self.assertEqual(payload['runtime_elapsed_seconds'], 1.8)
        self.assertEqual(payload['freshness_limit_seconds'], 2.)
        self.assertEqual(self.app.evidence.mark.call_args.kwargs['source'],
                         {'sequence': 5, 'monotonic': 10.})

    def test_pending_hand_boundary_remains_blocked_after_result_expiry(self):
        self.app.runtime_advice_pipeline.hand_boundary_pending = True
        self.tick(12.1)
        self.read(9, 12.3)
        self.read(12, 12.5)
        event = self.app.evidence.mark.call_args.args[1]
        self.assertFalse(event['display_allowed'])
        self.assertIn('live_hand_boundary_unconfirmed', event['issues'])

    def show_public_reading(self):
        app = self.app
        del app._consume_public_result
        app.live_guard.last_result = None
        app.public_previous = None
        app.timeline_hand = 2
        app.timeline_scores = (1000, 1000)
        app.ui_gold_tile = 'S8'
        app.match_header_status = Mock()
        app.score_header_status = Mock()
        app.vision_status = Mock()
        self.queue_public_reading(captured=7.5, remaining=81)
        self.tick(12.)
        self.assertEqual(app.ui_remaining_tiles, 81)

    def queue_public_reading(self, *, captured, remaining):
        observation = PublicStateObservation(1000, 1000, 2, remaining, 2, 2, 2)
        self.app.public_result_queue.put((
            'ok', SimpleNamespace(observation=observation),
            {'sequence': 7, 'monotonic': captured}, .1,
        ))

    def test_public_reading_expires_once_while_ocr_remains_busy_then_recovers(self):
        self.show_public_reading()
        app = self.app
        public_queue = app.public_result_queue
        app.public_busy = True
        self.tick(12.5)
        self.assertEqual(app.ui_remaining_tiles, 81)

        self.tick(12.6)
        self.assertIsNone(app.ui_hand_number)
        self.assertIsNone(app.ui_score_pair)
        self.assertIsNone(app.ui_remaining_tiles)
        self.assertTrue(app.runtime_advice_pipeline.hand_boundary_pending)
        self.assertIs(app.public_result_queue, public_queue)
        self.assertTrue(app.public_busy)
        self.assertEqual(app.public_previous.remaining_tiles, 81)
        self.assertEqual(app.evidence.mark.call_args.args[0], 'PUBLIC_STATE_EXPIRED')
        self.assertEqual(app.evidence.mark.call_args.kwargs['source']['monotonic'], 7.5)
        marks = app.evidence.mark.call_count
        self.tick(12.7)
        self.assertEqual(app.evidence.mark.call_count, marks)

        self.queue_public_reading(captured=12., remaining=80)
        self.tick(12.8)
        self.assertEqual(app.ui_remaining_tiles, 80)
        self.assertFalse(app.runtime_advice_pipeline.hand_boundary_pending)
        self.read(9, 12.9)
        self.read(12, 13.1)
        self.assertTrue(app.evidence.mark.call_args.args[1]['display_allowed'])
        self.assertEqual(app.evidence.mark.call_args.args[1]['gold_tile'], 'S8')

    def test_queued_fresh_public_reading_supersedes_old_reading_before_expiry(self):
        self.show_public_reading()
        self.queue_public_reading(captured=12., remaining=80)
        self.tick(12.6)
        self.assertEqual(self.app.ui_remaining_tiles, 80)
        self.assertFalse(self.app.runtime_advice_pipeline.hand_boundary_pending)
        self.assertEqual([call.args[0] for call in self.app.evidence.mark.call_args_list],
                         ['PUBLIC_STATE', 'PUBLIC_STATE'])

    def test_feedback_saves_visible_ocr_with_its_own_source_and_age(self):
        self.show_public_reading()
        app = self.app
        partial = PublicStateObservation(None, None, 2, 80, 0, 2, 2)
        ocr_source = {'sequence': 7, 'monotonic': 12.}
        app.public_result_queue.put(('ok', SimpleNamespace(observation=partial),
                                     ocr_source, .1))
        self.tick(12.2)
        self.assertEqual(app.public_previous.score_pair, (1000, 1000))

        app.frame = object()
        app.source = {'sequence': 9, 'monotonic': 12.2}
        app.evidence.path = Path('session')
        app.evidence.save_frame.return_value = app.evidence.path / 'frames' / 'feedback.png'
        app.evidence_status = Mock()
        self.now.return_value = 13.
        app.mark_feedback('RECOGNITION_ERROR')
        saved = app.evidence.save_frame.call_args.kwargs
        self.assertEqual(saved['source'], app.source)
        self.assertEqual(saved['payload']['public_state_source'], ocr_source)
        self.assertEqual(saved['payload']['public_state_age_seconds'], 1.)
        self.assertIsNone(saved['payload']['public_state']['top_right_score'])
        self.assertEqual(saved['payload']['public_state']['remaining_tiles'], 80)

        self.now.return_value = 17.1
        app.mark_feedback('RECOGNITION_ERROR')
        stale = app.evidence.save_frame.call_args.kwargs['payload']
        self.assertIsNone(stale['public_state'])
        self.assertEqual(stale['public_state_source'], ocr_source)

    def motion_result(self, captured=12., end=7):
        report = runtime_report(frames=(end-2, end-1, end))
        report.update(geometry_untrusted=True, components=[],
                      geometry_issues=['layout_not_stable_across_frames'])
        self.app.runtime_result_queue.put(('ok', 'runtime-live', 0, captured, report))
        self.app._consume_runtime_result()
        self.assertIn('BLOCKED', self.app.hint_status.set.call_args.args[0])

    def prepare_motion(self, trial=True):
        app = self.app
        app.single_source_hand_trial = Mock()
        app.single_source_hand_trial.get.return_value = trial
        app.runtime_worker_thread = None
        app.last_runtime_started = 12.
        self.motion_result()
        app.runtime_frames = deque([(7, 12., Mock()), (8, 12.1, Mock()), (9, 12.2, Mock())])
        app.live_guard.observe(9, 12.2)
        return app

    @patch('workspace.hint_alpha.app.threading.Thread')
    def test_motion_rechecks_once_then_waits_normal_interval(self, worker):
        app = self.prepare_motion()
        app._schedule_runtime_read(12.2)
        worker.return_value.start.assert_called_once()
        self.assertTrue(app.runtime_motion_retry_active)
        self.now.return_value = 12.25
        self.motion_result(12.2, 9)
        self.assertIsNone(app.runtime_motion_retry_after)
        worker.return_value.is_alive.return_value = False
        app._schedule_runtime_read(12.4)
        worker.return_value.start.assert_called_once()
        app._schedule_runtime_read(12.5)
        self.assertEqual(worker.return_value.start.call_count, 2)
        self.assertFalse(app.runtime_motion_retry_active)

    @patch('workspace.hint_alpha.app.threading.Thread')
    def test_motion_respects_busy_fresh_frames_and_boundary(self, worker):
        app = self.prepare_motion()
        self.assertEqual(app.runtime_motion_retry_after, 12.)
        app.runtime_busy = True
        app._schedule_runtime_read(12.2)
        app.runtime_busy = False
        app.runtime_worker_thread = Mock()
        app._schedule_runtime_read(12.2)
        app.runtime_worker_thread = None
        app.runtime_frames[1] = (8, 12., Mock())
        app._schedule_runtime_read(12.2)
        app.runtime_frames[1] = (8, 12.1, Mock())
        app.runtime_observation_not_before = 12.
        app._schedule_runtime_read(12.2)
        worker.assert_not_called()

    @patch('workspace.hint_alpha.app.threading.Thread')
    def test_motion_outside_trial_keeps_default_interval(self, worker):
        app = self.prepare_motion(False)
        app._schedule_runtime_read(12.3)
        worker.assert_not_called()
        app._schedule_runtime_read(12.4)
        worker.return_value.start.assert_called_once()

    @patch('workspace.hint_alpha.app.threading.Thread')
    def test_expiry_cancels_motion_retry(self, worker):
        app = self.prepare_motion()
        app._expire_runtime_advice()
        self.assertIsNone(app.runtime_motion_retry_after)
        app._schedule_runtime_read(12.2)
        worker.assert_not_called()

    def submit_count_conflict(self, trial=True, end=7, captured=12., trusted=True):
        app = self.app
        app._gold_hand_number = None
        app.single_source_hand_trial = Mock()
        app.single_source_hand_trial.get.return_value = trial
        report = runtime_report(gold='S8', frames=(end-2, end-1, end))
        del report['components'][14:16]
        report['concealed_tile_count'] = 14
        if not trusted:
            report['components'][0].update(tile_id='UNKNOWN', identity_reason='below_confidence_threshold')
            report['all_concealed_tile_ids_trusted'] = False
        self.now.return_value = captured + .05
        app.runtime_result_queue.put(('ok', 'runtime-live', 0, captured, report))
        app._consume_runtime_result()
        self.assertIn('BLOCKED', app.hint_status.set.call_args.args[0])
        return app.evidence.mark.call_args.args[1]

    @patch('workspace.hint_alpha.app.threading.Thread')
    def test_missing_index_does_not_delay_one_count_recheck(self, worker):
        app = self.app
        app.last_runtime_started = 12.
        app.runtime_worker_thread = None
        event = self.submit_count_conflict()
        self.assertEqual(event['early_check_requested'], 'concealed_hand_count')
        app.runtime_frames = deque([(7, 12., Mock()), (8, 12.1, Mock()), (9, 12.2, Mock())])
        app.live_guard.observe(9, 12.2)
        app._schedule_runtime_read(12.2)
        worker.return_value.start.assert_called_once()
        event = self.submit_count_conflict(end=9, captured=12.2)
        self.assertTrue(event['motion_recovery'])
        self.assertIsNone(event['early_check_requested'])
        self.assertIsNone(app.runtime_motion_retry_after)

    def test_untrusted_hand_does_not_request_count_recheck(self):
        event = self.submit_count_conflict(trusted=False)
        self.assertFalse(event['hand_trusted'])
        self.assertIsNone(self.app.runtime_motion_retry_after)

    def test_standard_mode_does_not_request_count_recheck(self):
        self.submit_count_conflict(trial=False)
        self.assertIsNone(self.app.runtime_motion_retry_after)

    def test_recovered_hand_still_needs_normal_identity_confirmation(self):
        app = self.app
        self.submit_count_conflict()
        app.runtime_motion_retry_active = True
        for end, captured in ((9, 12.2), (12, 12.5)):
            app.live_guard.observe(end, captured)
            self.now.return_value = captured + .05
            report = runtime_report(gold='S8', frames=(end-2, end-1, end))
            app.runtime_result_queue.put(('ok', 'runtime-live', 0, captured, report))
            app._consume_runtime_result()
            event = app.evidence.mark.call_args.args[1]
            self.assertFalse(event['safe_for_executor'])
            self.assertEqual(event['display_allowed'], end == 12)
            app.runtime_motion_retry_active = False

    def submit_draw_gap(self, trial=True, retry=False):
        app = self.app
        app._gold_hand_number = None
        app.single_source_hand_trial = Mock()
        app.single_source_hand_trial.get.return_value = trial
        app.runtime_motion_retry_active = retry
        report = runtime_report(gold='S8', frames=(5, 6, 7))
        draw = dict(report['components'][15], region_candidate='draw_visual',
                    tile_id='UNKNOWN', identity_reason='below_confidence_threshold')
        report['components'].insert(16, draw)
        report.update(concealed_tile_count=17, all_concealed_tile_ids_trusted=False)
        app.runtime_result_queue.put(('ok', 'runtime-live', 0, 12., report))
        app._consume_runtime_result()
        self.assertIn('BLOCKED', app.hint_status.set.call_args.args[0])
        return app.evidence.mark.call_args.args[1]

    def test_unknown_draw_requests_fresh_pixels_without_guessing(self):
        event = self.submit_draw_gap()
        self.assertEqual(event['early_check_requested'], 'draw_identity')
        self.assertIsNone(event['hand'][-1])
        self.assertFalse(event['display_allowed'])
        self.assertEqual(self.app.runtime_motion_retry_after, 12.)

    def test_unknown_draw_cannot_chain_rechecks(self):
        self.assertIsNone(self.submit_draw_gap(retry=True)['early_check_requested'])

    def test_unknown_draw_preserves_standard_cadence(self):
        self.assertIsNone(self.submit_draw_gap(trial=False)['early_check_requested'])

    def test_fast_poll_waits_only_for_current_worker(self):
        app = self.app
        worker = app.runtime_worker_thread = Mock()
        results = app.runtime_result_queue
        app._drain_live_results = Mock()
        app._poll_runtime_result(worker, results)
        app.after.assert_called_once_with(20, app._poll_runtime_result, worker, results)
        app.after.reset_mock()
        worker.is_alive.return_value = False
        app._poll_runtime_result(worker, results)
        results.put("ready")
        app._poll_runtime_result(Mock(), results)
        app._poll_runtime_result(worker, queue.Queue())
        app.runtime_busy = False
        app._poll_runtime_result(worker, results)
        app._drain_live_results.assert_not_called()
        app.after.assert_not_called()

    def test_fast_poll_consumes_once_in_public_first_order(self):
        app = self.app
        worker = app.runtime_worker_thread = Mock()
        results = app.runtime_result_queue
        calls = []
        app._consume_public_result = lambda: calls.append("public")
        app._expire_public_observation = lambda now: calls.append("expiry")
        def consume():
            calls.append(results.get_nowait())
            app.runtime_busy = False
        app._consume_runtime_result = consume
        app.live_guard.last_result = 12.
        results.put("runtime")
        app._poll_runtime_result(worker, results)
        app._poll_runtime_result(worker, results)
        self.assertEqual(calls, ["public", "expiry", "runtime"])
        app.after.assert_not_called()

    def test_fast_poll_records_queue_wait_once(self):
        app = self.app
        worker = app.runtime_worker_thread = Mock()
        report = runtime_report(gold='S8', frames=(5, 6, 7))
        report['runtime_ready_monotonic'] = 12.085
        app.runtime_result_queue.put(('ok', 'runtime-live', 0, 12., report))
        app._poll_runtime_result(worker, app.runtime_result_queue)
        event = app.evidence.mark.call_args.args[1]
        self.assertAlmostEqual(event['result_queue_wait_seconds'], .015)
        count = app.evidence.mark.call_count
        self.tick(12.15)
        self.assertEqual(app.evidence.mark.call_count, count)

    def test_fast_poll_discards_expired_capture(self):
        app = self.app
        worker = app.runtime_worker_thread = Mock()
        results = app.runtime_result_queue
        results.put(("error", "runtime-live", 0, 12., "stale"))
        self.now.return_value = 14.1
        app._poll_runtime_result(worker, results)
        self.assertIsNot(app.runtime_result_queue, results)
        self.assertFalse(app.live_guard.active)
        self.assertFalse(app.runtime_busy)
        self.assertFalse(results.empty())

    def prepare_pass_review(self):
        app = self.app
        app.pass_review_button = Mock()
        app.manual_active = False
        app.live_guard.last_result = 12.
        app._clear_pass_review()
        snap = SimpleNamespace(own_hand=('P1', 'P2', 'P3', 'S1', 'S1'),
            hand_trusted=True, gold_trusted=True, gold_tile='E',
            meld_trusted=(True, False), melds=(((), (), (), ()), ()))
        result = SimpleNamespace(phase='POST_DRAW_COMPLETE')
        def show(pair=False, label=None, allowed=True, clear=True, step=.4, gap=.05):
            captured = self.now.return_value + step
            app.live_guard.last_frame = app.live_guard.last_result = captured
            self.now.return_value = captured + .01
            return app._completion_review(snap, result, allowed, pair, label, '向听提示：完成',
                                          clear_since=captured - gap if clear else None)
        return snap, show

    def test_pass_requires_manual_confirmation_and_same_hand(self):
        snap, show = self.prepare_pass_review()
        app = self.app
        show()
        self.assertIsNone(app._pass_hand)
        show(True, '自摸')
        show(clear=False)
        self.assertIsNone(app._pass_hand)
        self.assertEqual(show(), '向听提示：完成')
        self.assertIsNone(app._pass_text)
        app._review_after_pass()
        self.assertIn('手动确认', show())
        snap.own_hand = ('P1', 'P2', 'P3', 'S2', 'S2')
        self.assertEqual(show(), '向听提示：完成')
        self.assertIsNone(app._pass_hand)

    def test_pair_reappearing_block_or_expiry_cancels_pass(self):
        _, show = self.prepare_pass_review()
        for reset in (lambda: show(True), lambda: show(allowed=False),
                      lambda: self.app.live_guard.invalidate()):
            self.app.live_guard.active = True
            show(True, '游金')
            show()
            reset()
            self.app._review_after_pass()
            self.assertIsNone(self.app._pass_text)

    def test_fresh_hand_does_not_extend_old_prompt(self):
        _, show = self.prepare_pass_review()
        show(True, '自摸')
        show()
        self.assertIsNotNone(self.app._pass_hand)
        show(step=1.)
        show(step=1.)
        self.assertIsNone(self.app._pass_key)
        self.app.pass_review_button.configure.assert_called_with(state='disabled')

    def test_both_clear_frames_must_follow_prompt_in_order(self):
        _, show = self.prepare_pass_review()
        show(True, '游金')
        show(step=.1)
        self.assertIsNone(self.app._pass_hand)
        for gap in (.6, 0., -1.):
            show(gap=gap)
            self.assertIsNone(self.app._pass_hand)
        show()
        self.assertIsNotNone(self.app._pass_hand)

    def test_click_after_prompt_timeout_with_fresh_result(self):
        _, show = self.prepare_pass_review()
        show(True, '自摸')
        show(step=1.)
        self.now.return_value += 1.1
        self.assertFalse(self.app.live_guard.stale(self.now.return_value))
        self.app._review_after_pass()
        self.assertIsNone(self.app._pass_key)
        self.assertIsNone(self.app._pass_text)

    def test_occlusion_ends_confirmed_review(self):
        _, show = self.prepare_pass_review()
        show(True, '游金')
        show()
        self.app._review_after_pass()
        self.assertIn('手动确认', show())
        show(clear=False)
        self.assertEqual(show(), '向听提示：完成')
        self.assertIsNone(self.app._pass_key)
        self.assertIsNone(self.app._pass_hand)
