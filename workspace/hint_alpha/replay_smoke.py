"""Private, source-locked frame/video replay through the live advisory boundary.

Outputs are development diagnostics, never formal promotion evidence.
"""
from __future__ import annotations

import argparse
from collections import Counter, deque
from dataclasses import asdict
import hashlib
import json
import math
from pathlib import Path
import time

from .runtime_pipeline import evaluate_runtime_report


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


STRUCTURAL_INPUT_ISSUES = {
    'hand_identity': {'hand_untrusted', 'hand_identity_unknown', 'runtime_hand_not_fully_trusted'},
    'gold': {'gold_untrusted', 'gold_identity_unknown', 'runtime_gold_not_fully_trusted'},
    'meld_count': {'player_meld_count_untrusted', 'player_meld_count_invalid'},
    'concealed_hand_count': {'concealed_hand_count_invalid'},
}


def _concealed_gold_reference_rejections(row):
    components = (row.get('identity_observations') or {}).get('components') or ()
    # runtime_public_adapter builds own_hand in this same component order.
    # Preserve raw classifier rejections, but skip slots resolved by the trial.
    concealed = [item for item in components
                 if item.get('region_candidate') in {'hand', 'draw_visual'}]
    hand = (row.get('snapshot') or {}).get('own_hand') or ()
    return (
        item for index, item in enumerate(concealed)
        if not (row.get('hand_source_trial') and len(hand) == len(concealed)
                and hand[index] not in (None, '', 'UNKNOWN')
                and hand[index] == item.get('candidate_tile_id'))
        and item.get('tile_id') in (None, '', 'UNKNOWN')
        and item.get('identity_reason') == 'class_missing_real_gold_skin_example'
    )


def _primary_advice_blocker(row):
    """Bucket reported gates by priority; this is not causal/accuracy scoring."""
    hint = row.get('hint') or {}
    issues = set(hint.get('issues') or ())
    if row.get('hand_boundary_pending') or issues & {
            'live_hand_boundary_unconfirmed', 'replay_hand_boundary_unconfirmed'}:
        if not isinstance(row.get('snapshot'), dict) or 'hand_trusted' not in row['snapshot']:
            return 'hand_boundary'
        # An OCR gap can coincide with independent visual failures.
        # Pending itself masks Gold, so never infer a Gold failure from it.
        if row.get('geometry_untrusted') is True:
            return 'geometry'
        if (row.get('snapshot') or {}).get('hand_trusted') is False and (
                issues & STRUCTURAL_INPUT_ISSUES['hand_identity']):
            return 'hand_identity'
        if 'basic_hand_number_unreadable' in issues and 'concealed_hand_count_invalid' in issues:
            return 'concealed_hand_count'
        return 'hand_boundary'
    if row.get('geometry_untrusted') is True:
        return 'geometry'
    if hint.get('allowed') is True:
        return 'display_policy'
    if any(i.startswith(('physical_copy_overflow:', 'invalid_tile_identity:',
                         'meld_identity_structure_conflict:'))
           or i == 'playable_gold_copy_overflow' for i in issues):
        return 'state_conflict'
    if any(i.startswith('live_identity_') or i == 'live_hand_meld_waiting_confirmation'
           for i in issues):
        return 'stability'
    for category, matching_issues in STRUCTURAL_INPUT_ISSUES.items():
        if issues & matching_issues:
            if category == 'hand_identity' and any(_concealed_gold_reference_rejections(row)):
                return 'concealed_gold_reference_missing'
            return category
    return 'other_state_or_policy'


def _blocked_hand_stage(row):
    """Classify available diagnostic evidence without inferring missed tiles."""
    if row.get('geometry_untrusted') is True:
        return 'geometry_untrusted'
    components = (row.get('identity_observations') or {}).get('components')
    if components is None:
        return 'component_evidence_missing'
    hand = [component for component in components
            if component.get('region_candidate') in {'hand', 'draw_visual'}]
    if not hand:
        return 'no_concealed_components_reported'
    if any(component.get('tile_id') in (None, '', 'UNKNOWN') for component in hand):
        return 'concealed_component_identity_unconfirmed'
    return 'concealed_components_labeled_hand_still_blocked'


def summarize_windows(rows):
    """Describe observed advice transitions without claiming unseen recovery."""
    runs = []
    rejection_issues = Counter()
    structural_blockers = Counter()
    public_context = Counter()
    input_issues = Counter()
    input_issue_combinations = Counter()
    hand_stages = Counter()
    missing_gold_candidates = Counter()
    missing_gold_locations = {}
    geometry_region_changes = Counter()
    geometry_change_patterns = Counter()
    for row in rows:
        allowed = row['display_allowed'] is True
        public_context.update(issue for issue in set(row['hint']['issues'])
            if issue.startswith(('river_', 'meld_identity_unknown:'))
            or issue in {'player_river_missing', 'opponent_river_missing',
                         'opponent_meld_missing', 'meld_untrusted:1',
                         'manual_public_identity_unavailable'})
        if not allowed:
            issues = set(row['hint']['issues'])
            rejection_issues.update(issues)
            blocker = _primary_advice_blocker(row)
            structural_blockers[blocker] += 1
            if blocker == 'geometry' and 'layout_not_stable_across_frames' in (row.get('geometry_issues') or ()):
                counts = [
                    frame['region_counts'] for frame in (row.get('geometry_frame_diagnostics') or ())
                    if frame.get('trusted') is True and isinstance(frame.get('region_counts'), dict)
                ]
                regions = sorted({region for frame_counts in counts for region in frame_counts})
                changed = [
                    region for region in regions
                    if len({frame_counts.get(region, 0) for frame_counts in counts}) > 1
                ]
                geometry_region_changes.update(changed)
                if len(counts) < 2:
                    pattern = 'insufficient_trusted_frames'
                else:
                    pattern = '+'.join(changed) or 'same_region_counts'
                geometry_change_patterns[pattern] += 1
            if blocker == 'concealed_gold_reference_missing':
                # Count the same candidate once per window, even across multiple slots.
                candidates = {item.get('candidate_tile_id')
                              for item in _concealed_gold_reference_rejections(row)}
                for tile in sorted(candidates - {None, '', 'UNKNOWN'}):
                    missing_gold_candidates[tile] += 1
                    location = {'frame': row['frames'][-1], 'seconds': row['source_seconds'][-1]}
                    bounds = missing_gold_locations.setdefault(tile, {'first': location})
                    bounds['last'] = location
            categories = tuple(category for category, matching_issues in STRUCTURAL_INPUT_ISSUES.items()
                               if issues & matching_issues)
            input_issues.update(categories)
            if 'hand_identity' in categories or 'concealed_hand_count' in categories:
                hand_stages[_blocked_hand_stage(row)] += 1
            if len(categories) > 1:
                input_issue_combinations['+'.join(categories)] += 1
        if not runs or runs[-1]['display_allowed'] != allowed:
            runs.append({'display_allowed': allowed, 'windows': 0,
                         'first_frame': row['frames'][-1],
                         'start_seconds': row['source_seconds'][-1]})
        runs[-1].update(last_frame=row['frames'][-1],
                        end_seconds=row['source_seconds'][-1])
        runs[-1]['windows'] += 1
    # Initial abstention followed by first acceptance is acquisition, not
    # recovery of previously displayed advice.
    recoveries = sum(
        not runs[index - 1]['display_allowed']
        and runs[index]['display_allowed']
        and any(run['display_allowed'] for run in runs[:index - 1])
        for index in range(1, len(runs))
    )
    return {'advice_runs': runs, 'recovered_advice_runs': recoveries,
            'rejection_issue_windows': dict(sorted(rejection_issues.items())),
            'structural_blocker_windows': dict(structural_blockers.most_common()),
            'geometry_region_count_change_windows': dict(geometry_region_changes.most_common()),
            'geometry_region_count_change_patterns': dict(geometry_change_patterns.most_common()),
            'missing_concealed_gold_candidate_windows': dict(missing_gold_candidates.most_common()),
            'missing_concealed_gold_candidate_locations': missing_gold_locations,
            'public_context_issue_windows': dict(sorted(public_context.items())),
            'blocked_window_input_issues': dict(input_issues.most_common()),
            'blocked_window_input_issue_combinations': dict(input_issue_combinations.most_common()),
            'blocked_hand_stage_windows': dict(hand_stages.most_common())}


class ReplayPixelHashes:
    """Bounded per-replay cache for overlapping immutable decoder samples."""
    def __init__(self):
        self.entries = {}
        self.hits = self.misses = 0

    def __call__(self, sample):
        import weakref
        frame, pts, image = sample
        key = (frame, pts)
        stored = self.entries.get(key)
        if stored is not None and stored[0]() is image:
            self.hits += 1
            return stored[1]
        self.misses += 1
        value = hashlib.sha256(image.tobytes()).hexdigest()
        try:
            self.entries[key] = weakref.ref(image), value
        except TypeError:
            return value
        if len(self.entries) > 12:
            self.entries.pop(next(iter(self.entries)))
        return value


def evaluate_burst(samples, *, session, dataset_root, epoch=0, reader=None,
                   pipeline=None, confirm_with_prior=False, previous_captured=None, pixel_hashes_for=None):
    """Samples are unique (frame index, source seconds, RGB image) captures."""
    ids = [item[0] for item in samples]
    times = [item[1] for item in samples]
    if len(samples) != 3 or len(set(ids)) != 3 or ids != sorted(ids):
        raise ValueError('Require three distinct ordered source frame indices')
    if any(not math.isfinite(t) or t < 0 for t in times):
        raise ValueError("Source timestamps must be finite and nonnegative")
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError('Source frame timestamps must increase')
    span = times[-1] - times[0]
    # Subtracting frame-derived float timestamps can round an exact 0.8 s up.
    sparse = span > 0.8 and not math.isclose(span, 0.8, rel_tol=0.0, abs_tol=1e-9)
    if reader is None:
        from workspace.vision.tiles_runtime_v0_2.runtime_reader import read_stable_frames
        reader = read_stable_frames
    started = time.perf_counter()
    report = reader([item[2] for item in samples], dataset_root,
                    frame_ids=ids, session=session, confidence_threshold=0.82)
    report['stream_epoch'] = epoch
    if confirm_with_prior and pipeline is not None and not sparse:
        from .live_guard import eligible_prior_identity
        prior = reader([item[2] for item in samples], dataset_root,
            frame_ids=ids, session=session, confidence_threshold=0.82,
            identity_frame_id=ids[-2])
        prior['stream_epoch'] = epoch
        report['prior_identity_report'] = prior
        report['prior_identity_captured'] = times[-2]
        eligible = eligible_prior_identity(report, captured=times[-1],
            previous_captured=previous_captured, now=times[-1], max_age=2.0)
        if eligible is not None:
            pipeline.evaluate(eligible, captured=times[-2], experimental=True)
    runtime_finished = time.perf_counter()
    # Sparse screenshots may diagnose pixels, but do not establish live stability.
    if sparse:
        report = {**report, 'geometry_untrusted': True,
                  'geometry_issues': ['sparse_source_burst']}
    if pipeline is None:
        advisory = evaluate_runtime_report(report, captured=times[-1], experimental=True)
    else:
        advisory = pipeline.evaluate(report, captured=times[-1], experimental=True)
    advisory_finished = time.perf_counter()
    pixel_hashes = ([pixel_hashes_for(item) for item in samples] if pixel_hashes_for is not None
                    else [hashlib.sha256(item[2].tobytes()).hexdigest() for item in samples])
    hashing_finished = time.perf_counter()
    return {
        'frames': ids, 'source_seconds': times,
        'pixel_sha256': pixel_hashes,
        'elapsed_ms': round((hashing_finished - started) * 1000, 3),
        'timings_ms': {
            'runtime': round((runtime_finished - started) * 1000, 3),
            'snapshot_advice': round((advisory_finished - runtime_finished) * 1000, 3),
            'pixel_hashing': round((hashing_finished - advisory_finished) * 1000, 3),
        },
        'runtime_diagnostics': {
            key: report.get(key) for key in (
                'standard_class_coverage', 'classification_domain_coverage',
                'real_gold_skin_evidence', 'confidence_threshold',
                'current_session_excluded_from_templates',
            )
        },
        # Preserve raw candidates and exact gate reasons. An UNKNOWN snapshot
        # alone cannot distinguish a wrong candidate from a rejected one.
        'identity_observations': {
            'components': report.get('components', []),
            'gold_frames': report.get('gold_identity_observations', []),
        },
        'advice_mode': 'stateful' if pipeline is not None else 'stateless',
        'snapshot': asdict(advisory.snapshot), 'hint': asdict(advisory.hint),
        'display_allowed': advisory.display_allowed,
        'hand_source_trial': advisory.hand_source_trial,
        'opening_fact': asdict(advisory.opening_fact),
        'sparse_source_burst': sparse,
        'geometry_issues': report.get('geometry_issues', []),
        'geometry_frame_diagnostics': report.get('geometry_frame_diagnostics', []),
        'geometry_untrusted': report.get('geometry_untrusted', True),
        'safe_for_executor': False,
    }


def manifest_samples(path):
    from PIL import Image
    path = Path(path)
    source = json.loads(path.read_text(encoding='utf-8'))
    if not source.get('source_sha256') or not source.get('evidence_id'):
        raise ValueError('Frame manifest requires source SHA and evidence_id')
    for entry in source['selected_frames']:
        image_path = path.parent / entry['file']
        if sha256(image_path) != entry['sha256']:
            raise ValueError('Frame file SHA mismatch')
        with Image.open(image_path) as image:
            yield (entry['frame_index'], entry['time_ms'] / 1000, image.convert('RGB'))


def video_samples(path, *, expected_sha, start, duration, stride):
    import cv2
    from PIL import Image
    if sha256(path) != expected_sha:
        raise ValueError('Video source SHA mismatch')
    cap = cv2.VideoCapture(str(path))
    try:
        fps = cap.get(cv2.CAP_PROP_FPS)
        if not cap.isOpened() or fps <= 0:
            raise ValueError('Video cannot be decoded with valid FPS')
        first, last = int(start * fps), int((start + duration) * fps)
        cap.set(cv2.CAP_PROP_POS_FRAMES, first)
        for index in range(first, last):
            ok, frame = cap.read()
            if not ok:
                break
            if (index - first) % stride == 0:
                pts = cap.get(cv2.CAP_PROP_POS_MSEC) / 1000
                yield (index, pts, Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)))
    finally:
        cap.release()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--video', type=Path)
    group.add_argument('--frame-manifest', type=Path)
    parser.add_argument('--source-sha256')
    parser.add_argument('--source-session',
                        help='Known original Runtime session for template-session exclusion')
    parser.add_argument('--start', type=float, default=0)
    parser.add_argument('--duration', type=float, default=3)
    parser.add_argument('--stride', type=int, default=3)
    parser.add_argument('--dataset', type=Path, default=Path('dataset/tiles_runtime_v0_2'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--require-accepted', action='store_true',
                        help='Fail acceptance if no trusted structural advice window exists')
    parser.add_argument('--require-recovery', action='store_true',
                        help='Require accepted -> blocked -> accepted advice in this replay')
    parser.add_argument('--require-discard', action='store_true',
                        help='Require an accepted post-draw structural discard candidate')
    parser.add_argument('--stateful-advice', action='store_true',
                        help='Replay one hand with Gold memory and distinct-frame identity confirmation; not Windows live acceptance')
    parser.add_argument('--experimental-gold-model', type=Path,
                        help='Opt-in development scoring for explicit opened Gold only; keeps ordinary and playable Gold-hand classification unchanged')
    parser.add_argument('--experimental-edge-seams', action='store_true', help='Use tile edge bands instead of glyph valleys for joined-face splits')
    parser.add_argument('--manual-gold', help='Explicit user-selected opening Gold for this one-hand replay')
    parser.add_argument('--allow-single-source-hand', action='store_true', help='Internal structural trial of high-score hands without two-session support')
    parser.add_argument('--experimental-hand-packet', type=Path,
                        help='Private reviewed hand references plus shift3 NCC; offline development only')
    args = parser.parse_args()
    if args.source_session and not args.video:
        parser.error('--source-session is only valid with --video')
    if (args.stride < 1 or not math.isfinite(args.start)
            or not math.isfinite(args.duration) or args.start < 0 or args.duration <= 0):
        parser.error('Require positive duration/stride and nonnegative start')
    if args.video:
        if not args.source_sha256:
            parser.error('--video requires --source-sha256')
        digest = args.source_sha256
        session = args.source_session or 'private-replay-' + digest[:16]
        samples = video_samples(args.video, expected_sha=digest, start=args.start,
                                duration=args.duration, stride=args.stride)
    else:
        manifest = json.loads(args.frame_manifest.read_text(encoding='utf-8'))
        digest, session = manifest['source_sha256'], manifest['evidence_id']
        samples = manifest_samples(args.frame_manifest)
    window = deque(maxlen=3)
    rows = []
    reader = None
    if args.experimental_gold_model or args.experimental_hand_packet or args.experimental_edge_seams:
        from workspace.vision.tiles_runtime_v0_2.runtime_reader import (
            read_stable_frames, prepare_runtime_resources,
        )
        from workspace.vision.tiles_runtime_v0_2.gold_score_calibration import experimental_resources
        resources = dict(prepare_runtime_resources(args.dataset,session))
        if args.experimental_hand_packet:
            from workspace.vision.tiles_runtime_v0_2.experimental_hand_translation import with_private_hand_packet
            resources = with_private_hand_packet(resources,args.experimental_hand_packet)
        if args.experimental_gold_model:
            model = json.loads(args.experimental_gold_model.read_text())
            resources = experimental_resources(resources,args.dataset,model)
        if args.experimental_edge_seams:
            from functools import partial
            from workspace.vision.tiles_runtime_v0_2.dynamic_geometry import detect_dynamic_geometry
            resources['geometry_detector'] = partial(detect_dynamic_geometry, edge_seams=True)
        geometry_cache = {}
        def reader(images,dataset_root,**kwargs):
            return read_stable_frames(images,dataset_root,resources=resources,
                                      geometry_cache=geometry_cache,**kwargs)
    pipeline = None
    if args.stateful_advice or args.manual_gold or args.allow_single_source_hand:
        from .runtime_pipeline import RuntimeAdvicePipeline
        from .live_snapshot_stability import LiveSnapshotStability
        pipeline = RuntimeAdvicePipeline(stability_tracker=LiveSnapshotStability(),
                                         allow_unvalidated_hand_sources=args.allow_single_source_hand)
        if args.manual_gold:
            pipeline.select_manual_gold(args.manual_gold,source_session=session,stream_epoch=0)
    for sample in samples:
        window.append(sample)
        if len(window) == 3:
            rows.append(evaluate_burst(tuple(window), session=session,
                                       dataset_root=args.dataset, pipeline=pipeline, reader=reader))
    if not rows:
        raise ValueError('Source contains fewer than three decoded samples')
    result = {
        'schema_version': 'hint_alpha_replay_smoke_v0_1',
        'experimental_edge_seams': args.experimental_edge_seams,
        'manual_gold_tile': args.manual_gold,
        'single_source_hand_trial': args.allow_single_source_hand,
        'classifier_mode': ('experimental_hand_translation_and_gold' if args.experimental_hand_packet and args.experimental_gold_model
                            else 'experimental_hand_translation' if args.experimental_hand_packet
                            else 'experimental_opened_gold_score' if args.experimental_gold_model else 'baseline'),
        'experimental_hand_packet_sha256': sha256(args.experimental_hand_packet) if args.experimental_hand_packet else None,
        'experimental_gold_model_sha256': sha256(args.experimental_gold_model) if args.experimental_gold_model else None,
        'source_sha256': digest, 'session': session,
        'session_binding': ('explicit_original_session' if args.source_session else
                            'sha_derived_no_match_exclusion_claim' if args.video else
                            'frame_manifest_evidence_id'),
        'original_match_count': 1, 'formal_promotion_evidence': False,
        'safe_for_executor': False, 'identity_threshold': 0.82,
        'clock': 'offline_source_time_not_live_latency_gate',
        'advice_mode': 'stateful' if pipeline is not None else 'stateless',
        'hand_scope': ('single_hand_no_automatic_hand_boundary_reset' if pipeline is not None
                       else 'independent_windows'),
        'windows_capture_validated': False,
        'accepted_windows': sum(row['display_allowed'] for row in rows),
        'blocked_windows': sum(not row['display_allowed'] for row in rows),
        'discard_windows': sum(
            row['display_allowed'] and row['hint']['phase'] == 'POST_DRAW'
            and bool(row['hint']['best_discards']) for row in rows
        ),
        **summarize_windows(rows),
        'rows': rows,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({k: v for k, v in result.items() if k != 'rows'}))
    if args.require_accepted and not result['accepted_windows']:
        raise SystemExit('Acceptance incomplete: zero trusted advice windows; report retained')
    if args.require_recovery and not result['recovered_advice_runs']:
        raise SystemExit('Acceptance incomplete: no observed advice recovery; report retained')
    if args.require_discard and not result['discard_windows']:
        raise SystemExit('Acceptance incomplete: no trusted discard candidates; report retained')


if __name__ == '__main__':
    main()
