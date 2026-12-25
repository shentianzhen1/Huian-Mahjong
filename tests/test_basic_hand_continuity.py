from types import SimpleNamespace
import unittest

from tests.test_live_opening_tracker import runtime_report
from workspace.hint_alpha.runtime_pipeline import RuntimeAdvicePipeline, evaluate_runtime_report
from workspace.hint_alpha.live_snapshot_stability import LiveSnapshotStability


def unreadable():
    return SimpleNamespace(hand_number=None, hand_votes=0, issues=("hand_unreadable",))


class BasicHandContinuityTests(unittest.TestCase):
    def setUp(self):
        self.pipeline = RuntimeAdvicePipeline(stability_tracker=LiveSnapshotStability())

    def read(self, frame, time, **kwargs):
        report = runtime_report(frames=(frame-2, frame-1, frame), **kwargs)
        return self.pipeline.evaluate(report, captured=time, experimental=True)

    def begin_gap(self, manual=False):
        if manual:
            self.pipeline.select_manual_gold("B", source_session="runtime-live", stream_epoch=0)
        self.read(3, 1.)
        self.assertTrue(self.read(6, 1.3).display_allowed)
        self.pipeline.hand_boundary_pending = True
        self.pipeline.continuity.observe(unreadable(), True)

    def test_gap_keeps_current_votes_and_never_grants_public_counts(self):
        self.begin_gap()
        self.assertTrue(self.read(9, 1.6).display_allowed)
        result = self.read(12, 1.9)
        self.assertTrue(result.display_allowed)
        self.assertTrue(self.pipeline.continuity.basic)
        self.assertIn("basic_hand_number_unreadable", result.hint.issues)
        self.assertFalse(result.hint.visible_remainders_used)
        self.assertFalse(result.opening_fact.state_tracker_ready)
        self.assertFalse(result.safe_for_executor)
        self.assertTrue(self.read(15, 3.31).display_allowed)

    def test_manual_selection_is_scoped_and_reset_breaks_continuity(self):
        self.begin_gap(manual=True)
        self.read(9, 1.6, include_gold=False)
        self.assertTrue(self.read(12, 1.9, include_gold=False).display_allowed)
        self.pipeline.reset()
        self.assertIsNone(self.pipeline.manual_gold)
        self.assertFalse(self.read(15, 2.1).display_allowed)

    def test_missing_automatic_gold_cannot_use_opening_memory(self):
        self.begin_gap()
        self.assertFalse(self.read(9, 1.6, include_gold=False).display_allowed)
        self.assertFalse(self.pipeline.continuity.basic)

    def test_different_gold_or_capture_scope_revokes_confirmation(self):
        for change in (dict(gold="M4"), dict(epoch=3), dict(session="other")):
            with self.subTest(change=change):
                self.pipeline = RuntimeAdvicePipeline(stability_tracker=LiveSnapshotStability())
                self.begin_gap(manual=True)
                self.assertFalse(self.read(9, 1.6, **change).display_allowed)
                self.assertFalse(self.pipeline.continuity.basic)

    def test_no_previous_hint_or_number_required(self):
        for observation in (None, unreadable(), SimpleNamespace(hand_number=None, issues=("hand_consensus",))):
            self.setUp()
            self.pipeline.hand_boundary_pending = True
            self.pipeline.continuity.observe(observation, True)
            self.assertFalse(self.read(9, 10.).display_allowed)
            self.assertTrue(self.read(12, 10.3).display_allowed)
            self.assertFalse(self.read(15, 30., gold="M4").display_allowed)
            self.assertTrue(self.read(18, 30.3, gold="M4").display_allowed)

    def test_positive_boundary_signals_isolate_previous_hand(self):
        for observation in (SimpleNamespace(hand_number=3, hand_votes=1),
                            SimpleNamespace(hand_number=None, issues=("score_changed_inside_hand",))):
            self.pipeline = RuntimeAdvicePipeline(stability_tracker=LiveSnapshotStability())
            self.begin_gap()
            self.pipeline.continuity.observe(observation, True)
            self.assertFalse(self.read(9, 1.6).display_allowed)
            self.assertFalse(self.read(12, 1.9).display_allowed)

    def test_live_binding_uses_same_policy_but_retains_fresh_votes(self):
        self.begin_gap()
        with self.pipeline.bind():
            for frame, allowed in ((9, True), (12, True)):
                report = runtime_report(frames=(frame-2, frame-1, frame))
                result = evaluate_runtime_report(report, captured=frame / 6., experimental=True)
                self.assertEqual(result.display_allowed, allowed)
        self.assertEqual(self.pipeline.stability_tracker._last_frame, 12)
