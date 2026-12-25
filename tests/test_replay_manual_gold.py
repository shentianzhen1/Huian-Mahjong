import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from workspace.hint_alpha import video_test
from workspace.vision.tiles_v0_1.public_state import PublicStateObservation


class ReplayManualGoldTests(unittest.TestCase):
    def test_bad_choices_fail_before_decoding(self):
        for packet, mapping in [(None, {7: "B"}), ("p", {True: "B"}),
                                ("p", {9: "B"}), ("p", {7: "UNKNOWN"})]:
            with self.assertRaises(ValueError):
                video_test.run_video_test("unused", dataset_root=".",
                                          reference_packet=packet, manual_gold_by_hand=mapping)

    def test_wait_for_confirmed_hand_and_clear_on_transition(self):
        seen = []

        def evaluate(samples, *, pipeline, session, **kwargs):
            selection = pipeline.manual_gold
            if selection:
                self.assertEqual(selection.source_session, session)
                self.assertEqual(selection.stream_epoch, 0)
            seen.append(selection.tile_id if selection else None)
            return dict(display_allowed=False, frames=[s[0] for s in samples],
                        source_seconds=[s[1] for s in samples], snapshot={},
                        hint=dict(issues=["blocked"], phase=None, best_discards=[]))

        def observation(hand, votes):
            return SimpleNamespace(observation=PublicStateObservation(
                top_right_score=1000, bottom_left_score=1000, hand_number=hand,
                remaining_tiles=80, score_votes=2, hand_votes=votes,
                remaining_votes=2, issues=(),
            ))

        reader = SimpleNamespace(read_window=Mock(side_effect=[
            observation(7, 1), observation(7, 2), observation(8, 2),
        ]))
        samples = [(i, i * .2, object()) for i in range(7)]
        with (
            patch.object(video_test, "probe_video", return_value={
                "fps": 30., "duration_seconds": 3., "frame_count": 90,
            }),
            patch.object(video_test, "sha256", return_value="b" * 64),
            patch.object(video_test, "REPLAY_OCR_INTERVAL_SECONDS", 0.),
            patch.object(video_test, "iter_video_samples", return_value=iter(samples)),
            patch.object(video_test, "evaluate_burst", side_effect=evaluate),
        ):
            report = video_test.run_video_test(
                "test.mp4", dataset_root=".", reference_packet="p",
                sample_interval_seconds=.2, public_reader=reader, manual_gold_by_hand={7: "B"},
            )
        self.assertEqual(seen, [None, "B", None])
        self.assertEqual(report["source"]["manual_gold_applied"], [7])
        self.assertFalse(report["safe_for_executor"])
