import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from workspace.hint_alpha.video_test import (REPLAY_OCR_INTERVAL_SECONDS, VideoTimelineAccumulator, automatic_sample_interval, build_video_timeline, render_video_timeline, render_video_timeline_event, run_video_test, summarize_video_test)
from workspace.vision.tiles_v0_1.public_state import PublicStateObservation





class ReplayOCRCacheTests(unittest.TestCase):
    def test_only_identical_prepared_crops_reuse_successful_ocr_text(self):
        from workspace.hint_alpha.video_test import ReplayOCRCache

        def crop(pixels):
            return SimpleNamespace(shape=(1, 2), dtype=SimpleNamespace(str="|u1"),
                                   tobytes=lambda: pixels)

        backend = unittest.mock.Mock(side_effect=[RuntimeError("timeout"), "2/8", "3/8"])
        cache = ReplayOCRCache(backend)
        with self.assertRaisesRegex(RuntimeError, "timeout"):
            cache(crop(b"ab"))
        self.assertEqual(cache(crop(b"ab")), "2/8")
        self.assertEqual(cache(crop(b"ab")), "2/8")
        self.assertEqual(cache(crop(b"ac")), "3/8")
        self.assertEqual((cache.hits, cache.misses), (1, 3))
        self.assertEqual(backend.call_count, 3)


class AutomaticVideoParameterTests(unittest.TestCase):
    def test_short_match_uses_point_three_seconds(self):
        meta = {"fps": 60.0, "duration_seconds": 600.0}
        self.assertAlmostEqual(automatic_sample_interval(meta), 0.3, places=6)

    def test_reference_trial_uses_denser_automatic_sampling(self):
        meta = {"fps": 30.0, "duration_seconds": 600.0}
        self.assertAlmostEqual(automatic_sample_interval(meta, reference_trial=True), 0.2)
        self.assertAlmostEqual(automatic_sample_interval(meta), 0.3)

    def test_explicit_dense_sampling_applies_with_or_without_trial_references(self):
        meta = {"fps": 30.0, "duration_seconds": 600.0}
        for trial in (False, True):
            self.assertAlmostEqual(
                automatic_sample_interval(meta, reference_trial=trial, dense_sampling=True),
                0.1,
            )

    def test_longer_match_stays_inside_temporal_window(self):
        medium = {"fps": 30.0, "duration_seconds": 1200.0}
        long = {"fps": 60.0, "duration_seconds": 2400.0}
        self.assertLessEqual(automatic_sample_interval(medium) * 2, 0.8)
        self.assertLessEqual(automatic_sample_interval(long) * 2, 0.8)
        self.assertAlmostEqual(automatic_sample_interval(medium), 0.3, places=6)
        self.assertAlmostEqual(automatic_sample_interval(long), 0.3, places=6)

class CompletionCueTests(unittest.TestCase):
    def test_action_pair_needs_both_labels_and_margin(self):
        from workspace.hint_alpha.video_test import _classify_controls, _ZIMO, _YOUJIN, _PASS
        self.assertEqual(_classify_controls(_ZIMO, _PASS), '自摸')
        self.assertEqual(_classify_controls(_YOUJIN, _PASS), '游金')
        self.assertIsNone(_classify_controls(_ZIMO, [0] * len(_PASS)))
        self.assertIsNone(_classify_controls([80] * len(_ZIMO), _PASS))
        mix = [(x+y)/2 for x, y in zip(_ZIMO, _YOUJIN)]
        self.assertIsNone(_classify_controls(mix, _PASS))

    def test_no_wait_marker_in_completed_message(self):
        from workspace.hint_alpha.video_test import completion_message
        self.assertNotIn('等待', completion_message(False))
        self.assertIn('自摸 / 过', completion_message(True, '自摸'))
        self.assertIn('游金 / 过', completion_message(True, '游金'))
        self.assertNotIn('游金 / 过', completion_message(False, '游金'))

    def test_pair_needs_both_controls_and_supported_geometry(self):
        from workspace.hint_alpha.video_test import possible_action_pair
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("optional Pillow")
        im = Image.new("RGB", (560, 258), "#005060")
        from workspace.hint_alpha.video_test import control_area_clear
        self.assertTrue(control_area_clear(im))
        draw = ImageDraw.Draw(im)
        draw.ellipse((383, 159, 417, 193), fill="#bd2521")
        self.assertFalse(possible_action_pair(im))
        self.assertFalse(control_area_clear(im))
        draw.ellipse((438, 162, 464, 188), fill="#003733")
        draw.rectangle((448, 169, 451, 181), fill="white")
        self.assertTrue(possible_action_pair(im))
        self.assertFalse(possible_action_pair(im.resize((560, 420))))
        self.assertFalse(possible_action_pair(None))

    def test_central_animation_with_clear_button_area(self):
        from workspace.hint_alpha.video_test import central_action_overlay, control_area_clear
        try:
            from PIL import Image, ImageDraw
        except ImportError:
            self.skipTest("optional Pillow")
        im = Image.new("RGB", (560, 258), "#005060")
        draw = ImageDraw.Draw(im)
        draw.rectangle((270, 160, 280, 171), fill="#ffc320")
        self.assertFalse(central_action_overlay(im))
        draw.rectangle((240, 160, 320, 188), fill="#ffc320")
        self.assertTrue(control_area_clear(im))
        self.assertTrue(central_action_overlay(im))

    def test_visible_controls_never_authorize_discard(self):
        from workspace.hint_alpha.video_test import completion_message
        self.assertIn('疑似', completion_message(True))
        self.assertNotIn('疑似', completion_message(False))
        self.assertIn('暂不建议弃牌', completion_message(True))

    def test_only_displayed_completions_count(self):
        rows = [dict(display_allowed=allowed, possible_action_pair=pair,
                     frames=[i, i+1, i+2], source_seconds=[i, i+.2, i+.4],
                     snapshot=dict(hand_trusted=False, own_hand=[], gold_trusted=False),
                     hint=dict(phase=phase, best_discards=[], issues=[]))
                for i, (allowed, pair, phase) in enumerate([
                    (True, True, "POST_DRAW_COMPLETE"), (True, False, "POST_DRAW_COMPLETE"),
                    (False, True, "POST_DRAW_COMPLETE"), (True, True, "PRE_DRAW")])]
        stats = summarize_video_test(rows, [], {"width": 2796, "height": 1290})["runtime"]
        self.assertEqual(stats["structure_complete_windows"], 2)
        self.assertEqual(stats["complete_with_possible_action_pair"], 1)
        self.assertEqual(stats["discard_windows"], 0)


    def test_offline_delta_tolerates_unknown_number_without_authorizing_actions(self):
        from workspace.hint_alpha.video_test import _completion_transitions

        def sample(t, phase, tiles):
            return dict(display_allowed=True, hint=dict(phase=phase),
                        snapshot=dict(timestamp_seconds=t, own_hand=tiles, gold_tile="E",
                                      meld_trusted=[True, False], melds=[[(), (), (), ()], []],
                                      hand_trusted=True, gold_trusted=True, stream_epoch=0))
        tiles = ["P1", "P2", "P3", "S1", "S1"]
        rows = [sample(1., "POST_DRAW_COMPLETE", tiles),
                dict(display_allowed=False, hand_boundary_pending=True, snapshot=dict(stream_epoch=0)),
                sample(2., "PRE_DRAW", tiles[:-1]), sample(2.4, "PRE_DRAW", tiles[:-1])]
        result, = _completion_transitions(rows, [])
        self.assertEqual(result["missing_tile"], "S1")
        self.assertIn("S1", result["structural_candidates"])
        self.assertTrue(result["boundary_pending_seen"])
        self.assertFalse(result["action_confirmed"])
        self.assertFalse(result["safe_for_executor"])
        self.assertNotIn("best_discards", rows[0]["hint"])
        boundary = dict(gold_hand_boundary=dict(reset_reason="sequential_hand"))
        self.assertEqual(_completion_transitions(rows, [{}, boundary, {}, {}]), [])
        self.assertEqual(_completion_transitions(rows[:-1], []), [])
        for change in (dict(timestamp_seconds=4.), dict(gold_tile="P1"), dict(stream_epoch=1),
                       dict(own_hand=["S1"] * 4), dict(hand_trusted=False)):
            changed = dict(rows[-1], snapshot={**rows[-1]["snapshot"], **change})
            self.assertEqual(_completion_transitions(rows[:-1] + [changed], []), [])


class VideoTestSummaryTests(unittest.TestCase):
    def test_summary_is_development_only_and_keeps_unknowns_explicit(self):
        runtime_rows = [
            {
                "display_allowed": True,
                "frames": [1, 2, 3],
                "source_seconds": [0.0, 0.2, 0.4],
                "snapshot": {
                    "hand_trusted": True,
                    "own_hand": ["M1"] * 16,
                    "gold_trusted": True,
                    "gold_tile": "M6",
                },
                "hint": {"phase": "PRE_DRAW", "best_discards": [], "issues": []},
            },
            {
                "display_allowed": False,
                "frames": [2, 3, 4],
                "source_seconds": [0.2, 0.4, 0.6],
                "snapshot": {
                    "hand_trusted": False,
                    "own_hand": [],
                    "gold_trusted": False,
                    "gold_tile": None,
                },
                "hint": {"phase": None, "best_discards": [], "issues": ["hand_untrusted"]},
            },
        ]
        public_rows = [
            {
                "observation": {
                    "hand_number": 1,
                    "score_pair": [1000, 1000],
                    "issues": [],
                }
            },
            {"error": "OCRUnavailable: tesseract missing"},
        ]
        result = summarize_video_test(
            runtime_rows,
            public_rows,
            {"width": 2796, "height": 1290},
        )
        self.assertFalse(result["formal_promotion_evidence"])
        self.assertFalse(result["windows_capture_validated"])
        self.assertFalse(result["safe_for_executor"])
        self.assertEqual(result["runtime"]["accepted_windows"], 1)
        self.assertEqual(result["runtime"]["blocked_windows"], 1)
        self.assertEqual(result["runtime"]["gold_tile_votes"], {"M6": 1})
        self.assertEqual(result["public_state"]["hand_number_votes"], {"1": 1})
        self.assertEqual(result["public_state"]["error_windows"], 1)


class VideoTimelineDraftTests(unittest.TestCase):
    def test_builds_only_observed_high_level_events_and_stays_partial(self):
        runtime_rows = [
            {
                "source_seconds": [0.0, 0.2, 0.4],
                "snapshot": {
                    "hand_trusted": True,
                    "own_hand": ["M1", "M2", "M3"],
                    "gold_trusted": True,
                    "gold_tile": "P6",
                },
                "hint": {"phase": "PRE_DRAW"},
            },
            {
                "source_seconds": [0.2, 0.4, 0.6],
                "snapshot": {
                    "hand_trusted": True,
                    "own_hand": ["M1", "M2", "M3"],
                    "gold_trusted": True,
                    "gold_tile": "P6",
                },
                "hint": {"phase": "PRE_DRAW"},
            },
            {
                "source_seconds": [10.0, 10.2, 10.4],
                "snapshot": {
                    "hand_trusted": True,
                    "own_hand": ["M1", "M2", "P3"],
                    "gold_trusted": True,
                    "gold_tile": "S2",
                },
                "hint": {"phase": "POST_DRAW"},
            },
        ]
        public_rows = [
            {"observation": {"hand_number": 1, "score_pair": [1000, 1000], "issues": []}},
            {"observation": {"hand_number": 1, "score_pair": [1000, 1000], "issues": []}},
            {"observation": {"hand_number": 2, "score_pair": [900, 1100], "issues": []}},
        ]
        source = {"sha256": "a" * 64, "session": "video-a"}
        timeline = build_video_timeline(runtime_rows, public_rows, source)
        kinds = [event["kind"] for event in timeline["events"]]
        self.assertEqual(
            kinds,
            [
                "HAND_START",
                "SCORE_BASELINE",
                "OPEN_GOLD",
                "PLAYER_HAND_SNAPSHOT",
                "HAND_START",
                "SETTLEMENT_SCORE_CHANGE",
                "OPEN_GOLD",
                "PLAYER_HAND_SNAPSHOT",
            ],
        )
        self.assertEqual(timeline["status"], "PARTIAL")
        self.assertFalse(timeline["public_actions_complete"])
        self.assertFalse(timeline["safe_for_executor"])
        text = "\n".join(render_video_timeline(timeline))
        self.assertIn("第1/8局开始", text)
        self.assertIn("开金：六筒", text)
        self.assertIn("结算方式 UNKNOWN", text)
        self.assertIn("流水状态：PARTIAL", text)


class IncrementalTimelineTests(unittest.TestCase):
    def test_observe_returns_only_new_lines_for_live_ui(self):
        source = {"sha256": "a" * 64, "session": "video-a"}
        acc = VideoTimelineAccumulator(source)
        runtime = {
            "source_seconds": [0.0, 0.2, 0.4],
            "snapshot": {
                "hand_trusted": True,
                "own_hand": ["M1", "M2", "M3"],
                "gold_trusted": True,
                "gold_tile": "P6",
            },
            "hint": {"phase": "PRE_DRAW"},
        }
        public = {
            "observation": {
                "hand_number": 1,
                "score_pair": [1000, 1000],
                "issues": [],
            }
        }
        created = acc.observe(runtime, public)
        self.assertEqual(
            [event["kind"] for event in created],
            ["HAND_START", "SCORE_BASELINE", "OPEN_GOLD", "PLAYER_HAND_SNAPSHOT"],
        )
        self.assertIn("第1/8局开始", render_video_timeline_event(created[0]))
        self.assertEqual(acc.observe(runtime, public), ())


class ReplayOcrCadenceTests(unittest.TestCase):
    def test_reuses_public_state_between_sparse_ocr_samples(self):
        samples = [
            (index, index * 0.2, object())
            for index in range(1, 9)
        ]

        def runtime_row(samples, **_):
            return {
                "display_allowed": False,
                "frames": [item[0] for item in samples],
                "source_seconds": [item[1] for item in samples],
                "snapshot": {
                    "hand_trusted": False,
                    "own_hand": [],
                    "gold_trusted": False,
                    "gold_tile": None,
                },
                "identity_observations": {"components": [
                    {"region_candidate": "hand", "tile_id": "M1"},
                    {"region_candidate": "draw_visual", "tile_id": "UNKNOWN",
                     "identity_reason": "below_confidence_threshold"},
                    {"region_candidate": "gold", "tile_id": "M6"},
                ]},
                "hint": {"phase": None, "best_discards": [], "issues": ["blocked"]},
            }

        observation = PublicStateObservation(
            top_right_score=1000,
            bottom_left_score=1000,
            hand_number=1,
            remaining_tiles=80,
            score_votes=2,
            hand_votes=2,
            remaining_votes=2,
            issues=(),
        )
        public_reader = SimpleNamespace()
        public_reader.read_window = unittest.mock.Mock(
            return_value=SimpleNamespace(observation=observation)
        )
        meta = {
            "path": "match.mp4",
            "width": 960,
            "height": 448,
            "fps": 30.0,
            "frame_count": 300,
            "duration_seconds": 10.0,
            "aspect_ratio": 960 / 448,
            "reference_frame_size": [2796, 1290],
            "reference_aspect_ratio": 2796 / 1290,
            "aspect_ratio_delta_percent": 1.0,
        }

        with TemporaryDirectory() as tmp:
            video = Path(tmp) / "match.mp4"
            video.write_bytes(b"fixture")
            with (
                patch("workspace.hint_alpha.video_test.probe_video", return_value=meta),
                patch("workspace.hint_alpha.video_test.sha256", return_value="b" * 64),
                patch(
                    "workspace.hint_alpha.video_test.iter_video_samples",
                    return_value=iter(samples),
                ),
                patch(
                    "workspace.hint_alpha.video_test.evaluate_burst",
                    side_effect=runtime_row,
                ),
            ):
                result = run_video_test(
                    video,
                    dataset_root="unused",
                    public_reader=public_reader,
                )

        diagnostic = result["rows"][0]["diagnostics"]
        self.assertEqual(diagnostic["hand_boxes"], 2)
        self.assertEqual(diagnostic["hand_identities"], 1)
        self.assertEqual(diagnostic["hand_unknown"], 1)
        self.assertEqual(diagnostic["hand_rejection_reasons"], {"below_confidence_threshold": 1})
        self.assertIn("opencv", result["runtime_environment"])
        self.assertEqual(REPLAY_OCR_INTERVAL_SECONDS, 2.0)
        self.assertEqual(public_reader.read_window.call_count, 1)
        self.assertEqual(result["public_state"]["sampled_windows"], 1)
        self.assertGreater(result["public_state"]["reused_windows"], 0)
        self.assertEqual(result["performance"]["ocr_calls"], 1)
        self.assertEqual(result["performance"]["ocr_reused_windows"], 5)
        self.assertTrue(all(row["elapsed_ms"] == 0 for row in result["public_rows"] if row["reused"]))
        self.assertGreaterEqual(result["performance"]["ocr_total_ms"], 0)


class DirectVideoRunnerTests(unittest.TestCase):
    def test_decoder_failure_after_completed_window_writes_partial_report(self):
        from workspace.hint_alpha.video_test import VideoDecodeError

        def interrupted_samples():
            for frame, seconds in [(0, 0.0), (6, 0.2), (12, 0.4)]:
                yield frame, seconds, object()
            raise VideoDecodeError(17, "Video decoding stopped at frame 17")

        runtime = {
            "display_allowed": False,
            "frames": [0, 6, 12],
            "source_seconds": [0.0, 0.2, 0.4],
            "snapshot": {},
            "hint": {"issues": []},
        }
        public_reader = SimpleNamespace(
            read_window=unittest.mock.Mock(side_effect=RuntimeError("OCR unavailable"))
        )
        with TemporaryDirectory() as tmp:
            video = Path(tmp) / "match.mp4"
            video.write_bytes(b"fixture")
            report = Path(tmp) / "result.json"
            with (
                patch("workspace.hint_alpha.video_test.probe_video", return_value={"duration_seconds": 2.0}),
                patch("workspace.hint_alpha.video_test.iter_video_samples",
                      return_value=interrupted_samples()),
                patch("workspace.hint_alpha.video_test.evaluate_burst", return_value=runtime),
            ):
                result = run_video_test(
                    video, dataset_root=tmp, output_path=report,
                    public_reader=public_reader, sample_interval_seconds=0.2,
                )

            saved = json.loads(report.read_text(encoding="utf-8"))
            self.assertEqual(saved["decode_error"], result["decode_error"])
            self.assertEqual(saved["decode_error"]["frame_index"], 17)
            self.assertEqual(saved["decode_error"]["last_processed_frame"], 12)
            self.assertEqual(saved["decode_error"]["last_processed_seconds"], 0.4)
            self.assertEqual(saved["runtime"]["windows"], 1)
            self.assertEqual(saved["replay_coverage"], {
                "selected_start_seconds": 0.0,
                "selected_end_seconds": 2.0,
                "last_processed_frame": 12,
                "last_processed_seconds": 0.4,
            })
            self.assertFalse(saved["stopped_early"])
            summary = json.loads(Path(result["summary_path"]).read_text(encoding="utf-8"))
            self.assertNotIn("rows", summary)
            self.assertNotIn("path", summary["source"])
            self.assertEqual(summary["source"]["recognition_mode"], "standard")
            self.assertNotIn("reference_packet", summary["source"])
            self.assertEqual(summary["runtime_environment"], saved["runtime_environment"])
            self.assertIn("project_version", summary["runtime_environment"])
            self.assertIn("bundled_reference_count", summary["runtime_environment"])
            self.assertEqual(summary["replay_coverage"], saved["replay_coverage"])
            self.assertEqual(summary["decode_error"], saved["decode_error"])
            self.assertTrue(report.with_suffix(".timeline.json").exists())
            self.assertTrue(report.with_suffix(".timeline.txt").exists())

    def test_runtime_continues_when_public_ocr_errors(self):
        samples = [
            (1, 0.0, object()),
            (2, 0.2, object()),
            (3, 0.4, object()),
            (4, 0.6, object()),
        ]

        def runtime_row(samples, **_):
            ids = [item[0] for item in samples]
            seconds = [item[1] for item in samples]
            return {
                "display_allowed": True,
                "frames": ids,
                "source_seconds": seconds,
                "snapshot": {
                    "hand_trusted": True,
                    "own_hand": ["M1"] * 16,
                    "gold_trusted": True,
                    "gold_tile": "M6",
                },
                "hint": {"phase": "PRE_DRAW", "best_discards": [], "issues": []},
            }

        public_reader = SimpleNamespace()
        public_reader.read_window = unittest.mock.Mock(
            side_effect=[
                RuntimeError("ocr failed"),
                SimpleNamespace(
                    observation=PublicStateObservation(
                        top_right_score=1000,
                        bottom_left_score=1000,
                        hand_number=1,
                        remaining_tiles=80,
                        score_votes=2,
                        hand_votes=2,
                        remaining_votes=2,
                        issues=(),
                    )
                ),
            ]
        )

        meta = {
            "path": "match.mp4",
            "width": 2796,
            "height": 1290,
            "fps": 60.0,
            "frame_count": 600,
            "duration_seconds": 10.0,
            "aspect_ratio": 2796 / 1290,
            "reference_frame_size": [2796, 1290],
            "reference_aspect_ratio": 2796 / 1290,
            "aspect_ratio_delta_percent": 0.0,
        }

        with TemporaryDirectory() as tmp:
            video = Path(tmp) / "match.mp4"
            video.write_bytes(b"fixture")
            report = Path(tmp) / "result.json"
            with (
                patch("workspace.hint_alpha.video_test.probe_video", return_value=meta),
                patch("workspace.hint_alpha.video_test.sha256", return_value="a" * 64),
                patch(
                    "workspace.hint_alpha.video_test.iter_video_samples",
                    return_value=iter(samples),
                ),
                patch(
                    "workspace.hint_alpha.video_test.evaluate_burst",
                    side_effect=runtime_row,
                ),
            ):
                result = run_video_test(
                    video,
                    dataset_root="unused",
                    output_path=report,
                    public_reader=public_reader,
                )

            self.assertEqual(result["runtime"]["windows"], 2)
            self.assertEqual(result["runtime"]["accepted_windows"], 2)
            self.assertEqual(result["public_state"]["error_windows"], 1)
            self.assertEqual(result["public_state"]["hand_number_votes"], {"1": 1})
            self.assertTrue(report.exists())
            self.assertTrue(report.with_suffix(".timeline.json").exists())
            self.assertTrue(report.with_suffix(".timeline.txt").exists())
            saved = json.loads(report.read_text(encoding="utf-8"))
            self.assertFalse(saved["formal_promotion_evidence"])
            self.assertFalse(saved["safe_for_executor"])
            self.assertEqual(saved["timeline"]["status"], "PARTIAL")
            self.assertEqual(saved["performance"]["ocr_calls"], 2)
            self.assertTrue(all(row["elapsed_ms"] >= 0 for row in saved["public_rows"]))


class CountRecheckTests(unittest.TestCase):
    def test_trusted_hand_with_count_conflict_requests_new_pixels_without_hand_index(self):
        from workspace.hint_alpha.video_test import _count_recheck
        row = dict(snapshot={'hand_trusted': True},
                   diagnostics={'primary_advice_blocker': 'concealed_hand_count'})
        self.assertTrue(_count_recheck(row))
        for change in (dict(motion_recovery=True), dict(geometry_untrusted=True),
                       dict(display_allowed=True), dict(snapshot={'hand_trusted': False}),
                       dict(diagnostics={'primary_advice_blocker': 'hand_identity'}),
                       dict(diagnostics={'primary_advice_blocker': 'gold'})):
            with self.subTest(change=change):
                self.assertFalse(_count_recheck({**row, **change}))

    def test_recheck_rejects_changing_meld_count(self):
        from workspace.hint_alpha.video_test import _recovery_burst
        def detector(image, *, frame, session):
            components = [SimpleNamespace(region_candidate='hand')] * 13
            if frame > 1:
                components.append(SimpleNamespace(region_candidate='meld'))
            return SimpleNamespace(components=components, geometry_untrusted=False)
        samples = [(i, i/20, None) for i in (1, 2, 3)]
        self.assertIsNone(_recovery_burst(samples[:2], samples[-1], 0, detector, 'test', {}))


class HandGapTests(unittest.TestCase):
    def row(self, frame, tiles=(None, 'P1')):
        return dict(frames=[frame], source_seconds=[frame/10],
                    diagnostics={'primary_advice_blocker': 'hand_identity'},
                    snapshot={'own_hand': tiles}, identity_observations={'components': [
                        dict(region_candidate='hand', pixel_bbox=[10+i*15, 75, 10, 20])
                        for i in range(len(tiles))]})

    def test_draw_gap_requires_one_separate_last_slot(self):
        from workspace.hint_alpha.video_test import isolated_draw_gap
        tiles = ['P1', 'P2', 'P3', 'P4', None]
        components = [{'region_candidate': 'hand'}] * 4 + [{'region_candidate': 'draw_visual'}]
        self.assertTrue(isolated_draw_gap(tiles, components))
        self.assertFalse(isolated_draw_gap(tiles, components[:-1]))
        self.assertFalse(isolated_draw_gap(tiles, list(reversed(components))))
        self.assertFalse(isolated_draw_gap([None] + tiles[1:], components))
        self.assertFalse(isolated_draw_gap(tiles[:-1] + ['P5'], components))

    def test_followup_draw_crops_share_the_original_budget(self):
        from workspace.hint_alpha.video_test import _record_gap
        episodes, rows = [], []
        with patch('workspace.hint_alpha.video_test._gap_strip', return_value=True) as save:
            for start in range(0, 200, 20):
                for f in range(start, start+5):
                    row = self.row(f, ('P1', 'P2', 'P3', 'P4', None))
                    row['identity_observations']['components'][-1]['region_candidate'] = 'draw_visual'
                    rows.append(row)
                    _record_gap(episodes, rows, None, 'report.json')
        self.assertEqual(len(episodes), 10)
        self.assertEqual(save.call_count, 12)
        self.assertEqual([x['frame'] for x in episodes[0]['draw_followups']], [1, 2])
        self.assertNotIn('tile_strip', episodes[-1]['draw_followups'][0])

    def test_consecutive_gaps_track_peak_and_reset_on_break_or_count_change(self):
        from workspace.hint_alpha.video_test import _record_gap
        rows, episodes = [], []
        for row in (self.row(1), self.row(4, (None, None)), self.row(5, (None,)),
                    {}, self.row(7), self.row(25)):
            rows.append(row)
            _record_gap(episodes, rows, None, None)
        self.assertEqual(len(episodes), 4)
        self.assertEqual(episodes[0]['peak_missing'], 2)
        self.assertEqual(episodes[0]['first_missing_slots'], [1])
        self.assertEqual(episodes[0]['end_frame'], 4)

    def test_strip_only_contains_tile_crops_and_marks_unknown(self):
        from workspace.hint_alpha.video_test import _record_gap
        try:
            from PIL import Image
        except ImportError:
            self.skipTest('optional Pillow')
        with TemporaryDirectory() as folder:
            path = Path(folder) / 'out.json'
            image = Image.new('RGB', (200, 100), 'white')
            episodes = []
            _record_gap(episodes, [self.row(1)], image, path)
            with Image.open(path.parent / episodes[0]['first_tile_strip']) as strip:
                self.assertEqual(strip.size, (192, 120))
                self.assertEqual(strip.getpixel((0, 0)), (255, 85, 51))
                self.assertNotEqual(strip.getpixel((96, 0)), (255, 85, 51))
            bad = self.row(2)
            bad['identity_observations']['components'][0]['pixel_bbox'] = [0, 0, 200, 100]
            _record_gap(episodes, [bad], image, path)
            self.assertNotIn('first_tile_strip', episodes[-1])

    def test_failed_write_is_nonfatal_and_attempts_are_capped(self):
        from workspace.hint_alpha.video_test import _record_gap
        episodes = []
        with patch('workspace.hint_alpha.video_test._gap_strip', side_effect=OSError) as save:
            for i in range(15):
                _record_gap(episodes, [self.row(i)], None, 'test.json')
            self.assertEqual(save.call_count, 12)
        self.assertEqual(episodes[0]['strip_error'], 'OSError')
        self.assertEqual(len(episodes), 15)




class DrawGapReviewTests(unittest.TestCase):
    def timeline(self):
        before = ["E", "P6", "P6", "S1", "S2", "S3", "S7"]
        after = before[:-1] + ["S8"]
        def row(t, hand, visible=True):
            return dict(display_allowed=visible, hint=dict(phase="PRE_DRAW" if visible else None),
                        snapshot=dict(own_hand=hand, hand_trusted=visible, gold_trusted=True,
                                      gold_tile="E", stream_epoch=0, source_session="a",
                                      meld_trusted=[True], melds=[[(), (), ()]], timestamp_seconds=t))
        missing = row(.8, before + [None], False)
        missing["identity_observations"] = dict(components=[dict(region_candidate="hand")]*7
                                                + [dict(region_candidate="draw_visual")])
        blank = dict(row(1.2, [], False), geometry_untrusted=True)
        return [row(0, before), row(.4, before), missing, blank, row(1.6, after), row(2, after)]

    def test_offline_only_without_hand_number(self):
        from workspace.hint_alpha.video_test import _draw_gap_reviews
        rows = self.timeline()
        original = json.dumps(rows)
        review, = _draw_gap_reviews(rows, [])
        self.assertEqual((review["missing_tile"], review["added_tile"]), ("S7", "S8"))
        self.assertIn("S7", review["hypothetical_discards"])
        for field in ("display_allowed", "action_confirmed", "safe_for_executor"):
            self.assertFalse(review[field])
        self.assertEqual(json.dumps(rows), original)

    def test_ambiguous_changes_and_interrupted_sessions_do_not_reconstruct(self):
        from workspace.hint_alpha.video_test import _draw_gap_reviews
        for index, change in [(0, dict(hand_trusted=False)), (1, dict(gold_tile="M1")),
                              (2, dict(stream_epoch=1)), (3, dict(source_session="b")),
                              (4, dict(melds=[[(), ()]])), (5, dict(timestamp_seconds=6)),
                              (5, dict(own_hand=["P1"] * 7))]:
            rows = self.timeline()
            rows[index]["snapshot"].update(change)
            self.assertEqual(_draw_gap_reviews(rows, []), [])
        rows = self.timeline()
        self.assertEqual(_draw_gap_reviews(rows, [{}, {}, dict(
            gold_hand_boundary=dict(reset_reason="sequential_hand"))]), [])
        rows[2]["identity_observations"]["components"][-1]["region_candidate"] = "hand"
        self.assertEqual(_draw_gap_reviews(rows, []), [])

    def test_shifted_sample_only_accepts_a_matching_unstable_hand(self):
        from workspace.hint_alpha.video_test import _draw_gap_reviews
        rows = self.timeline()
        hand = rows[1]["snapshot"]["own_hand"] + ["S8"]
        rows.insert(3, dict(rows[2], snapshot=dict(rows[2]["snapshot"], own_hand=hand,
            timestamp_seconds=1.), diagnostics=dict(primary_advice_blocker="stability")))
        review, = _draw_gap_reviews(rows, [])
        self.assertTrue(review["matching_draw_seen"])
        self.assertFalse(review["display_allowed"])
        hand[-1] = "S9"
        self.assertEqual(_draw_gap_reviews(rows, []), [])


class ReplayWorkTests(unittest.TestCase):
    def test_cache_only_same_capture_and_same_run(self):
        from workspace.hint_alpha.replay_smoke import ReplayPixelHashes
        import hashlib
        hashes = ReplayPixelHashes()
        class Pixels:
            def __init__(self, data):
                self.tobytes = unittest.mock.Mock(return_value=data)
        first = Pixels(b"one")
        other = Pixels(b"two")
        self.assertEqual(hashes((1, .2, first)), hashlib.sha256(b"one").hexdigest())
        hashes((1, .2, first))
        self.assertEqual(first.tobytes.call_count, 1)
        self.assertEqual(hashes((1, .2, other)), hashlib.sha256(b"two").hexdigest())
        hashes((2, .4, first))
        self.assertEqual((hashes.hits, hashes.misses), (1, 3))
        ReplayPixelHashes()((2, .4, first))
        self.assertEqual(first.tobytes.call_count, 3)

    def test_unused_retry_skips_rgb_and_selected_retry_is_materialized(self):
        from collections import Counter
        from workspace.hint_alpha.video_test import _RetryImage, _retry_layout
        from unittest.mock import Mock
        import sys
        cv = Mock()
        cv.cvtColor.side_effect = lambda frame, code: frame
        counts = Counter()
        regular = ((0, 0, "A"), (12, .2, "B"), (24, .4, "C"))
        near = ((18, .3, _RetryImage("D", counts)), (21, .35, _RetryImage("E", counts)))
        def detect(image, frame, session):
            self.assertIsInstance(image, str)
            return SimpleNamespace(geometry_untrusted=False,
                components=[SimpleNamespace(region_candidate="hand")])
        self.assertEqual(_retry_layout(regular, near, "s", detect, {}), regular)
        self.assertEqual(counts["retry_converted"], 0)
        with patch.dict(sys.modules, {"cv2": cv, "PIL": SimpleNamespace(
                Image=SimpleNamespace(fromarray=lambda a:a))}):
            result = _retry_layout(regular, near, "s", detect,
                {("s", 0): SimpleNamespace(geometry_untrusted=True)})
        self.assertEqual(result, ((18,.3,"D"),(21,.35,"E"),regular[-1]))
        self.assertEqual(counts["retry_converted"], 2)
        self.assertEqual(cv.cvtColor.call_count, 2)


if __name__ == "__main__":
    unittest.main()
