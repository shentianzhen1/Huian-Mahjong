import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from types import SimpleNamespace
from workspace.hint_alpha.video_test import run_video_test
from tests.test_live_snapshot_stability import burst

class VideoReferencePolicyTests(unittest.TestCase):
    def test_pending_window_cannot_poison_gold_before_same_hand_recovery(self):
        from dataclasses import dataclass
        from tests.test_live_opening_tracker import runtime_report
        from workspace.hint_alpha.replay_smoke import evaluate_burst

        @dataclass
        class Observation:
            hand_number: object
            hand_votes: int = 2
            score_pair: object = None

        for pending in (Observation(None, 1), Observation(2, 1),
                        Observation(5), Observation(1), RuntimeError('OCR failed')):
            with self.subTest(pending=pending):
                public_sequence = iter((Observation(2), pending, Observation(2)))
                def public_read(*args, **kwargs):
                    observation = next(public_sequence)
                    if isinstance(observation, Exception):
                        raise observation
                    return SimpleNamespace(observation=observation)

                windows = []
                def evaluate(samples, **kwargs):
                    index = len(windows)
                    def runtime_read(images, root, *, frame_ids, identity_frame_id=None, **reader_kwargs):
                        report = runtime_report(gold='S8' if index == 0 else 'M4',
                            include_gold=index < 2, frames=frame_ids,
                            session=reader_kwargs['session'])
                        for component in report['components']:
                            component['frame'] = identity_frame_id or frame_ids[-1]
                        return report
                    result = evaluate_burst(samples, **{**kwargs, 'reader': runtime_read})
                    windows.append(result)
                    return result

                pixels = SimpleNamespace(tobytes=lambda: b'fixed synthetic pixels')
                with TemporaryDirectory() as tmp, \
                     patch('workspace.hint_alpha.video_test.probe_video', return_value={
                         'fps':30, 'duration_seconds':2, 'width':1108, 'height':512}), \
                     patch('workspace.hint_alpha.video_test.iter_video_samples', return_value=iter(
                         (i, i*.2, pixels) for i in range(7))), \
                     patch('workspace.hint_alpha.video_test.REPLAY_OCR_INTERVAL_SECONDS', .1), \
                     patch('workspace.hint_alpha.video_test.evaluate_burst', side_effect=evaluate):
                    video = Path(tmp) / 'v.mp4'
                    video.write_bytes(b'test')
                    result = run_video_test(video, dataset_root='unused', reference_packet='explicit.json',
                        public_reader=SimpleNamespace(read_window=public_read))
                unreadable = isinstance(pending, Exception) or pending.hand_number is None
                self.assertEqual([row['display_allowed'] for row in result['rows']],
                                 [True, unreadable, True])
                self.assertEqual(result['rows'][1]['snapshot']['gold_tile'],
                                 'M4' if unreadable else None)
                self.assertEqual('replay_hand_boundary_unconfirmed' in result['rows'][1]['hint']['issues'],
                                 not unreadable)
                self.assertEqual(result['rows'][2]['snapshot']['gold_tile'], 'S8')

    def test_missing_hand_number_cannot_use_persisted_gold(self):
        from tests.test_live_opening_tracker import runtime_report
        from workspace.hint_alpha.runtime_pipeline import RuntimeAdvicePipeline

        pipeline = RuntimeAdvicePipeline()
        pipeline.evaluate(runtime_report(gold="S8"), captured=1, experimental=True)
        pipeline.require_visible_gold = True
        advice = pipeline.evaluate(runtime_report(include_gold=False), captured=2, experimental=True)
        self.assertFalse(advice.display_allowed)
        self.assertIsNone(advice.snapshot.gold_tile)
        pipeline.require_visible_gold = False
        recovered = pipeline.evaluate(runtime_report(include_gold=False), captured=3, experimental=True)
        self.assertEqual(recovered.snapshot.gold_tile, "S8")

    def test_trial_pipeline_is_shared_and_confirms_current_hand(self):
        seen=[]
        def evaluate(samples, **kwargs):
            pipeline=kwargs['pipeline'];seen.append(pipeline)
            result=pipeline.evaluate(burst(samples[-1][0]),captured=samples[-1][1],experimental=True)
            self.assertEqual(result.display_allowed,len(seen)>1)
            self.assertFalse(result.safe_for_executor)
            return dict(display_allowed=result.display_allowed,frames=[x[0] for x in samples],
                source_seconds=[x[1] for x in samples],snapshot={'hand_trusted':False,'own_hand':[],'gold_trusted':False,'gold_tile':None},
                hint={'phase':None,'best_discards':[],'issues':[]})
        reader=SimpleNamespace(read_window=lambda *a,**k: (_ for _ in ()).throw(RuntimeError('no OCR')))
        with TemporaryDirectory() as tmp, patch('workspace.hint_alpha.video_test.probe_video',return_value={'fps':30,'duration_seconds':1,'width':1108,'height':512}), patch('workspace.hint_alpha.video_test.iter_video_samples',return_value=iter([(i,i*.2,object()) for i in range(1,7)])) as sampler, patch('workspace.hint_alpha.video_test.evaluate_burst',side_effect=evaluate):
            video=Path(tmp)/'v.mp4';video.write_bytes(b'test')
            run_video_test(video,dataset_root='unused',reference_packet='explicit.json',public_reader=reader)
            self.assertEqual(sampler.call_args.kwargs['sample_interval_seconds'], .2)
        self.assertEqual(len(seen),2)
        self.assertIs(seen[0],seen[1])
        self.assertTrue(seen[0].allow_unvalidated_hand_sources)

    def test_within_burst_confirms_two_frames_but_not_unknown_current(self):
        from copy import deepcopy
        from workspace.hint_alpha.replay_smoke import evaluate_burst
        from workspace.hint_alpha.runtime_pipeline import RuntimeAdvicePipeline
        from workspace.hint_alpha.live_snapshot_stability import LiveSnapshotStability
        for unknown in (False, True):
            def reader(images, root, *, identity_frame_id=None, **kwargs):
                report=deepcopy(burst(3))
                if identity_frame_id is not None:
                    for item in report['components']:
                        item['frame']=identity_frame_id
                elif unknown:
                    report['components'][0]['tile_id']='UNKNOWN'
                    report['components'][0]['identity_reason']='score_below_threshold'
                return report
            pipeline=RuntimeAdvicePipeline(stability_tracker=LiveSnapshotStability())
            samples=[(i,i*.2,SimpleNamespace(tobytes=lambda: b'pixels')) for i in (1,2,3)]
            result=evaluate_burst(samples,session='runtime-live',dataset_root='unused',reader=reader,pipeline=pipeline,confirm_with_prior=True)
            self.assertEqual(result['display_allowed'],not unknown)
            self.assertFalse(result['safe_for_executor'])

    def test_fresh_confirmed_hand_resets_before_current_advice(self):
        from dataclasses import dataclass
        @dataclass
        class Observation:
            hand_number: int
            hand_votes: int = 2
            score_pair: object = None
        for hands, expected in [([2,3,3], [1,2,2]), ([2,5,3], [1,1,2]),
                                ([2,1,2], [1,1,1])]:
            calls=[]
            reader=SimpleNamespace(read_window=lambda *a,**k: SimpleNamespace(
                observation=Observation(hands[len(calls)])))
            def evaluate(samples, **kwargs):
                calls.append(reset.call_count)
                return dict(display_allowed=False,frames=[x[0] for x in samples],
                    source_seconds=[x[1] for x in samples],
                    snapshot={'hand_trusted':False,'own_hand':[], 'gold_trusted':False,'gold_tile':None},
                    hint={'phase':None,'best_discards':[],'issues':[]})
            with TemporaryDirectory() as tmp, \
                 patch('workspace.hint_alpha.video_test.probe_video',return_value={'fps':30,'duration_seconds':8,'width':1108,'height':512}), \
                 patch('workspace.hint_alpha.video_test.iter_video_samples',return_value=iter([(i,float(i),object()) for i in range(7)])), \
                 patch('workspace.hint_alpha.video_test.evaluate_burst',side_effect=evaluate), \
                 patch('workspace.hint_alpha.runtime_pipeline.RuntimeAdvicePipeline.reset') as reset:
                video=Path(tmp)/'v.mp4';video.write_bytes(b'test')
                run_video_test(video,dataset_root='unused',reference_packet='explicit.json',public_reader=reader)
            self.assertEqual(calls,expected)

    def test_reference_replay_retries_initial_hand_before_next_full_read(self):
        from dataclasses import dataclass

        @dataclass
        class Observation:
            hand_number: object = None
            hand_votes: int = 0
            score_pair: object = None

        reads = []
        def full(images, **kwargs):
            reads.append(("full", tuple(images), kwargs["minimum_votes"]))
            return SimpleNamespace(observation=Observation())

        def hand_only(images, **kwargs):
            reads.append(("hand", tuple(images), kwargs["minimum_votes"]))
            observation = Observation() if len(reads) == 2 else Observation(1, 2)
            return SimpleNamespace(observation=observation)

        def evaluate(samples, **kwargs):
            return dict(display_allowed=False, frames=[x[0] for x in samples],
                        source_seconds=[x[1] for x in samples], snapshot={}, hint={"issues": []})

        with TemporaryDirectory() as tmp, \
             patch('workspace.hint_alpha.video_test.probe_video', return_value={'fps': 30, 'duration_seconds': 3}), \
             patch('workspace.hint_alpha.video_test.iter_video_samples',
                   return_value=iter((i, i * .2, i) for i in range(9))), \
             patch('workspace.hint_alpha.video_test.evaluate_burst', side_effect=evaluate), \
             patch('workspace.hint_alpha.runtime_pipeline.RuntimeAdvicePipeline.reset') as reset:
            video = Path(tmp) / 'video.mp4'
            video.write_bytes(b'test')
            result = run_video_test(video, dataset_root='unused', reference_packet='explicit.json',
                                    public_reader=SimpleNamespace(read_window=full, read_hand_window=hand_only))
        self.assertEqual(reads, [("full", (1, 2), 2), ("hand", (3, 4), 2), ("hand", (5, 6), 2)])
        reset.assert_called_once()
        self.assertTrue(result["public_rows"][-1]["reused"])
        resets = [row["gold_hand_boundary"]["reset_reason"] for row in result["public_rows"]]
        self.assertEqual(resets, [None, None, "initial_hand", None])
        self.assertEqual(result["public_rows"][-1]["gold_hand_boundary"]["confirmed_hand"], 1)


    def test_pending_hand_retries_ocr_without_lowering_consensus(self):
        from dataclasses import dataclass
        @dataclass
        class Observation:
            hand_number: object
            hand_votes: int = 2
            score_pair: object = None
            issues: tuple = ()
        reads=[]
        sequence=iter([Observation(2), Observation(3, 1, issues=("hand_consensus",)),
                       Observation(None, 0, issues=("hand_unreadable",)), Observation(3)])
        def read(images, **kwargs):
            reads.append(len(reads))
            return SimpleNamespace(observation=next(sequence))
        reset_counts=[]
        def evaluate(samples, **kwargs):
            reset_counts.append(reset.call_count)
            return dict(display_allowed=True,frames=[x[0] for x in samples],
                source_seconds=[x[1] for x in samples],
                snapshot={'hand_trusted':False,'own_hand':[], 'gold_trusted':False,'gold_tile':None},
                hint={'phase':None,'best_discards':[],'issues':[]})
        with TemporaryDirectory() as tmp, \
             patch('workspace.hint_alpha.video_test.probe_video',return_value={'fps':30,'duration_seconds':6,'width':1108,'height':512}), \
             patch('workspace.hint_alpha.video_test.iter_video_samples',return_value=iter([(i,i*.5,object()) for i in range(11)])), \
             patch('workspace.hint_alpha.video_test.evaluate_burst',side_effect=evaluate), \
             patch('workspace.hint_alpha.runtime_pipeline.RuntimeAdvicePipeline.reset') as reset:
            video=Path(tmp)/'v.mp4';video.write_bytes(b'test')
            result = run_video_test(video,dataset_root='unused',reference_packet='explicit.json',
                           public_reader=SimpleNamespace(read_window=read))
        self.assertEqual(len(reads),4)
        self.assertEqual(reset_counts,[1,1,1,1,2])
        self.assertEqual([row['display_allowed'] for row in result['rows']],
                         [True, True, False, False, True])
        boundaries = [row["gold_hand_boundary"] for row in result["public_rows"]]
        self.assertEqual([row["pause_reason"] for row in boundaries],
                         [None, None, "hand_not_confirmed", "hand_unreadable", None])
        self.assertEqual(boundaries[2]["last_hand_votes"], 1)
        self.assertEqual(boundaries[4]["last_observed_hand"], 3)
        intervals = result["public_state"]["hand_boundary_pause_intervals"]
        self.assertEqual(len(intervals), 1)
        self.assertEqual(intervals[0]["first_pending_frame"], 6)
        self.assertEqual(intervals[0]["last_pending_frame"], 8)
        self.assertEqual(intervals[0]["pause_reasons"], {"hand_unreadable": 1, "hand_not_confirmed": 1})
        self.assertEqual(intervals[0]["clearance"], {
            "frame": 10, "source_seconds": 5.0, "seconds_since_first_pending": 2.0,
            "confirmed_hand": 3, "gold_reset_reason": "sequential_hand",
        })

        for row in result['rows'][2:4]:
            self.assertEqual(row['hint']['status'], 'BLOCKED')
            self.assertIsNone(row['hint']['shanten'])
            self.assertEqual(row['hint']['best_discards'], [])
            self.assertIn('replay_hand_boundary_unconfirmed', row['hint']['issues'])
