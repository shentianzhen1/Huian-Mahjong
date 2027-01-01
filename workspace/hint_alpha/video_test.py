"""Direct local-video test path for Hint Alpha.

This module deliberately bypasses media players and Windows capture.  It decodes
original video pixels, sends the same three-frame bursts through the existing
Runtime Vision replay boundary, and runs PublicState OCR on the same samples.
Reports are local development diagnostics only; they are not promotion evidence.
"""
from __future__ import annotations

from collections import Counter, OrderedDict, deque
from dataclasses import asdict
import json
import math
import platform
import sys
from pathlib import Path
import time
from types import SimpleNamespace

from huian.version import PROJECT_VERSION

from .replay_smoke import ReplayPixelHashes, _primary_advice_blocker, evaluate_burst, sha256, summarize_windows
from .runtime_pipeline import confirmed_public_hand_boundary, public_hand_boundary_pending


REFERENCE_FRAME_SIZE = (2796, 1290)
DEFAULT_SAMPLE_INTERVAL_SECONDS = 0.20
DENSE_SAMPLE_INTERVAL_SECONDS = 0.10
REPLAY_OCR_INTERVAL_SECONDS = 2.0


class VideoDecodeError(ValueError):
    def __init__(self, frame_index, message):
        super().__init__(message)
        self.frame_index = frame_index


class ReplayOCRCache:
    """Reuse OCR text for identical prepared crops within one replay."""

    def __init__(self, backend):
        self.backend = backend
        self.entries = OrderedDict()
        self.hits = 0
        self.misses = 0

    def __call__(self, crop):
        key = (crop.shape, crop.dtype.str, crop.tobytes())
        if key in self.entries:
            self.hits += 1
            self.entries.move_to_end(key)
            return self.entries[key]
        self.misses += 1
        text = self.backend(crop)
        self.entries[key] = text
        if len(self.entries) > 32:
            self.entries.popitem(last=False)
        return text


def automatic_sample_interval(metadata, *, reference_trial=False, dense_sampling=False):
    """Choose a conservative no-input replay cadence from decoded metadata.

    Three sampled frames must stay within the existing <=0.8s temporal window,
    so the automatic cadence never exceeds 0.30s.  Longer recordings use a
    slightly wider interval to keep whole-match replay practical without
    changing any Vision confidence threshold.
    """
    fps = float(metadata["fps"])
    duration = float(metadata["duration_seconds"])
    if fps <= 0 or duration <= 0:
        raise ValueError("Video metadata is invalid")
    if dense_sampling:
        return DENSE_SAMPLE_INTERVAL_SECONDS
    # Offline replay values throughput over live-display latency.  A 0.30s
    # cadence still keeps a 3-sample burst within the existing <=0.8s temporal
    # gate (first-to-last ~=0.6s) while cutting short-video Runtime work by
    # roughly one third versus the earlier 0.20s cadence.
    target = 0.30
    stride = max(1, int(round(target * fps)))
    interval = stride / fps
    # Alternating trial windows need denser sampling for short draw opportunities.
    return min(interval, DEFAULT_SAMPLE_INTERVAL_SECONDS) if reference_trial else interval


def probe_video(path):
    """Return decode metadata without resizing or otherwise changing pixels."""
    import cv2

    path = Path(path)
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise ValueError("Video cannot be opened")
        fps = float(cap.get(cv2.CAP_PROP_FPS))
        frame_count = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        if fps <= 0 or frame_count <= 0 or width <= 0 or height <= 0:
            raise ValueError("Video metadata is invalid")
    finally:
        cap.release()

    duration = frame_count / fps
    aspect = width / height
    reference_aspect = REFERENCE_FRAME_SIZE[0] / REFERENCE_FRAME_SIZE[1]
    return {
        "path": str(path),
        "width": width,
        "height": height,
        "fps": fps,
        "frame_count": frame_count,
        "duration_seconds": duration,
        "aspect_ratio": aspect,
        "reference_frame_size": list(REFERENCE_FRAME_SIZE),
        "reference_aspect_ratio": reference_aspect,
        "aspect_ratio_delta_percent": abs(aspect / reference_aspect - 1.0) * 100.0,
    }


class _LayoutTriplet(tuple):
    """Three consecutive additional frames, outside the regular sampling clock."""


def _layout_probe(rows):
    """Use the last region only to request new pixels, never to infer tile identities."""
    if not rows:
        return None
    last = rows[-1]
    if last.get("motion_recovery") or not last.get("geometry_untrusted") or last.get("display_allowed"):
        return None
    diagnostics = last.get("geometry_frame_diagnostics") or ()
    counts = (diagnostics[-1].get("region_counts") or {}) if diagnostics else {}
    if not counts.get("hand") or counts.get("draw_visual") != 1:
        return None
    issues = last.get("geometry_issues") or ()
    if set(issues) == {"layout_not_stable_across_frames"}:
        return "early"
    if set(issues) == {"no_trusted_frames"}:
        return "late"
    return None


class _RetryImage:
    """Keep an owned OpenCV retrieval until the layout check needs RGB."""
    def __init__(self, bgr, counts):
        self.bgr, self.counts, self.image = bgr, counts, None
        counts["retry_frames"] += 1

    def rgb(self):
        if self.image is None:
            import cv2
            from PIL import Image
            self.image = Image.fromarray(cv2.cvtColor(self.bgr, cv2.COLOR_BGR2RGB))
            self.bgr = None
            self.counts["retry_converted"] += 1
        return self.image


def _rgb_sample(sample):
    if isinstance(sample[2], _RetryImage):
        return sample[0], sample[1], sample[2].rgb()
    return sample


def iter_video_samples(
    path,
    *,
    start_seconds=0.0,
    duration_seconds=0.0,
    sample_interval_seconds=None,
    stop_event=None,
    retry_samples=None,
    close_samples=None,
    recovery_requested=None,
    layout_requested=None,
    retry_counts=None,
):
    """Yield source-frame samples from the original video without resizing."""
    import cv2
    from PIL import Image

    meta = probe_video(path)
    start_seconds = float(start_seconds)
    duration_seconds = float(duration_seconds)
    sample_interval_seconds = (
        automatic_sample_interval(meta)
        if sample_interval_seconds is None
        else float(sample_interval_seconds)
    )
    if (
        not math.isfinite(start_seconds)
        or start_seconds < 0
        or not math.isfinite(duration_seconds)
        or duration_seconds < 0
        or not math.isfinite(sample_interval_seconds)
        or sample_interval_seconds <= 0
    ):
        raise ValueError("Require start>=0, duration>=0 and sample interval>0")

    fps = meta["fps"]
    start_frame = max(0, int(round(start_seconds * fps)))
    if start_frame >= meta["frame_count"]:
        raise ValueError("Selected video start is outside the recording")
    if duration_seconds == 0:
        end_frame = meta["frame_count"]
    else:
        end_frame = min(
            meta["frame_count"],
            int(round((start_seconds + duration_seconds) * fps)),
        )
    if end_frame <= start_frame:
        raise ValueError("Selected video range is empty")

    stride = max(1, int(round(sample_interval_seconds * fps)))
    cap = cv2.VideoCapture(str(path))
    try:
        # VFR random seeks can return different pixels for the advertised
        # ordinal. Decode from the beginning, including when only a later
        # window is requested, so evidence references identify actual frames.
        for skipped in range(start_frame):
            if stop_event is not None and stop_event.is_set():
                return
            if not cap.grab():
                raise VideoDecodeError(skipped, f"Video decoding stopped at frame {skipped} before selected start")
        extra = deque(maxlen=3)
        index = start_frame
        while index < end_frame:
            if stop_event is not None and stop_event.is_set():
                return
            ok = cap.grab()
            if not ok:
                raise VideoDecodeError(index, f"Video decoding stopped at frame {index} before selected end {end_frame}")
            offset = index - start_frame
            regular = offset % stride == 0
            # Trial windows end every two strides. Keep extra source
            # frames before each endpoint without changing the public OCR clock.
            gap = max(1, round(stride / 4))
            nearby = (retry_samples is not None and stride >= 4
                      and (2 * stride - offset % (2 * stride)) in (gap, 2 * gap))
            # A fast transition may settle only in the last two source frames.
            close = (close_samples is not None and gap >= 2
                     and (2 * stride - offset % (2 * stride)) in (1, 2))
            if (close_samples is not None and stride >= 4 and recovery_requested is not None
                    and stride - offset % (2 * stride) in (1, 2) and recovery_requested()):
                close = True
            # At most one extra triplet per two strides. A partial draw with
            # no trusted frame gets more settling time than a changing layout.
            probe_offset = None
            if layout_requested is not None and stride >= 8:
                phase = offset % (2 * stride)
                for mode, end in (("early", round(stride / 2)), ("late", round(1.5 * stride))):
                    if 0 <= end - phase <= 2 and layout_requested() == mode:
                        probe_offset = end - phase
                        break
            if regular or nearby or close or probe_offset is not None:
                ok, frame = cap.retrieve()
                if not ok:
                    raise VideoDecodeError(index, f"Video frame {index} could not be retrieved")
                pts = float(cap.get(cv2.CAP_PROP_POS_MSEC)) / 1000.0
                sample = (
                    index,
                    pts,
                    (_RetryImage(frame, retry_counts)
                     if retry_counts is not None and not regular and probe_offset is None
                     else Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))),
                )
                if regular:
                    yield sample
                else:
                    # At gap two the penultimate pair shares endpoint - 2.
                    # Decode once, keeping both retry windows intact.
                    if nearby:
                        retry_samples.append(sample)
                    if close:
                        close_samples.append(sample)
                    if probe_offset is not None:
                        extra.append(sample)
                        if probe_offset == 0 and len(extra) == 3:
                            yield _LayoutTriplet(extra)
                            extra.clear()
            index += 1
    finally:
        cap.release()


class VideoTimelineAccumulator:
    """Incrementally build the same fail-closed timeline shown in the UI."""

    def __init__(self, source):
        self.source = dict(source)
        self.events = []
        self.current_hand = None
        self.current_gold = None
        self.current_scores = None
        self.current_hand_tiles = None

    def _emit(self, timestamp, kind, *, actor="system", hand_number=None, **details):
        event = {
            "timestamp_seconds": round(float(timestamp), 6),
            "actor": actor,
            "kind": kind,
            "hand_number": hand_number,
            "evidence_grade": "UNKNOWN",
            "details": details,
        }
        self.events.append(event)
        return event

    def observe(self, runtime, public):
        times = runtime.get("source_seconds") or ()
        if not times:
            return ()
        timestamp = times[-1]
        created = []
        observation = public.get("observation") if isinstance(public, dict) else None

        if observation:
            hand_number = observation.get("hand_number")
            previous_hand = self.current_hand
            hand_changed = hand_number is not None and hand_number != self.current_hand
            if hand_changed:
                self.current_hand = hand_number
                self.current_gold = None
                self.current_hand_tiles = None
                created.append(self._emit(
                    timestamp,
                    "HAND_START",
                    hand_number=hand_number,
                    total_hands=8,
                    source="public_state_ocr",
                ))

            score_pair = observation.get("score_pair")
            if score_pair is not None:
                score_pair = tuple(score_pair)
                if score_pair != self.current_scores:
                    if self.current_scores is None:
                        created.append(self._emit(
                            timestamp,
                            "SCORE_BASELINE",
                            hand_number=self.current_hand,
                            top_right=score_pair[0],
                            bottom_left=score_pair[1],
                            source="public_state_ocr",
                        ))
                    else:
                        created.append(self._emit(
                            timestamp,
                            "SETTLEMENT_SCORE_CHANGE",
                            hand_number=(
                                previous_hand if hand_changed else self.current_hand
                            ),
                            top_right_before=self.current_scores[0],
                            bottom_left_before=self.current_scores[1],
                            top_right_after=score_pair[0],
                            bottom_left_after=score_pair[1],
                            settlement_kind="UNKNOWN",
                            source="public_state_ocr",
                        ))
                    self.current_scores = score_pair

        snapshot = runtime.get("snapshot") or {}
        if snapshot.get("gold_trusted") and snapshot.get("gold_tile"):
            gold = snapshot["gold_tile"]
            if gold != self.current_gold:
                self.current_gold = gold
                created.append(self._emit(
                    timestamp,
                    "OPEN_GOLD",
                    hand_number=self.current_hand,
                    tile=gold,
                    source="runtime_vision",
                ))

        if snapshot.get("hand_trusted") and snapshot.get("own_hand"):
            tiles = tuple(snapshot["own_hand"])
            signature = tuple(sorted(tiles))
            if signature != self.current_hand_tiles:
                self.current_hand_tiles = signature
                created.append(self._emit(
                    timestamp,
                    "PLAYER_HAND_SNAPSHOT",
                    actor="player",
                    hand_number=self.current_hand,
                    tile_count=len(tiles),
                    tiles=list(tiles),
                    phase=(runtime.get("hint") or {}).get("phase"),
                    source="runtime_vision",
                ))
        return tuple(created)

    def to_dict(self):
        return {
            "schema_version": "hint_alpha_video_timeline_draft_v0_1",
            "source_sha256": self.source.get("sha256"),
            "source_session": self.source.get("session"),
            "status": "PARTIAL",
            "public_actions_complete": False,
            "missing_channels": [
                "river_action_identity",
                "meld_action_identity",
                "opponent_concealed_hand",
                "hu_subtype_and_settlement_semantics",
            ],
            "formal_promotion_evidence": False,
            "safe_for_runtime": False,
            "safe_for_hint": False,
            "safe_for_executor": False,
            "events": list(self.events),
        }


def build_video_timeline(runtime_rows, public_rows, source):
    accumulator = VideoTimelineAccumulator(source)
    for index, runtime in enumerate(runtime_rows):
        public = public_rows[index] if index < len(public_rows) else {}
        accumulator.observe(runtime, public)
    return accumulator.to_dict()


def render_video_timeline_event(event):
    from workspace.vision.issue69_text_timeline import tile_text

    timestamp = event["timestamp_seconds"]
    kind = event["kind"]
    details = event.get("details") or {}
    hand_number = event.get("hand_number")
    prefix = f"{timestamp:.2f}s "
    if kind == "HAND_START":
        text = f"第{hand_number}/8局开始"
    elif kind == "OPEN_GOLD":
        text = f"开金：{tile_text(details.get('tile'))}"
    elif kind == "SCORE_BASELINE":
        text = (
            f"比分：我方 {details.get('bottom_left')} / "
            f"对方 {details.get('top_right')}"
        )
    elif kind == "SETTLEMENT_SCORE_CHANGE":
        text = (
            "比分变化："
            f"我方 {details.get('bottom_left_before')}→{details.get('bottom_left_after')}，"
            f"对方 {details.get('top_right_before')}→{details.get('top_right_after')} "
            "（结算方式 UNKNOWN）"
        )
    elif kind == "PLAYER_HAND_SNAPSHOT":
        tiles = " ".join(tile_text(tile) for tile in details.get("tiles", ()))
        text = f"我方手牌快照（{details.get('tile_count')}张）：{tiles}"
    else:
        text = f"{kind}（UNKNOWN）"
    return prefix + text


def render_video_timeline(timeline):
    lines = [
        render_video_timeline_event(event)
        for event in timeline.get("events", ())
    ]
    if not lines:
        lines.append("未形成可信流水事件；保持 UNKNOWN。")
    lines.append(
        "流水状态：PARTIAL；弃牌/吃/碰/杠等公共动作需通过 #69 公共区域证据后再升级。"
    )
    return lines


def hand_boundary_pause_intervals(public_rows):
    """Group sampled pending windows and report the first clear observation."""
    intervals = []
    active = None
    for row in public_rows:
        boundary = row.get("gold_hand_boundary")
        if boundary is None:
            active = None
            continue
        frame = row["frames"][-1]
        seconds = row["source_seconds"][-1]
        if boundary["pending"]:
            if active is None:
                active = {
                    "first_pending_frame": frame,
                    "first_pending_seconds": seconds,
                    "confirmed_hand_before_pause": boundary["confirmed_hand"],
                    "pending_windows": 0,
                    "pause_reasons": {},
                    "clearance": None,
                }
                intervals.append(active)
            active["last_pending_frame"] = frame
            active["last_pending_seconds"] = seconds
            active["pending_windows"] += 1
            reason = boundary.get("pause_reason") or "unreported"
            counts = active["pause_reasons"]
            counts[reason] = counts.get(reason, 0) + 1
        elif active is not None:
            active["clearance"] = {
                "frame": frame,
                "source_seconds": seconds,
                "seconds_since_first_pending": round(seconds - active["first_pending_seconds"], 6),
                "confirmed_hand": boundary["confirmed_hand"],
                "gold_reset_reason": boundary["reset_reason"],
            }
            active = None
    return intervals


def summarize_hand_rejections(rows):
    """Count unresolved proposals, never inferred tile identities or unique frames."""
    combinations = Counter()
    candidates = Counter()
    affected = Counter()
    reasons = Counter()
    unknown_counts = Counter()
    missing = 0
    for row in rows:
        components = (row.get("identity_observations") or {}).get("components") or ()
        hand = [c for c in components if c.get("region_candidate") in ("hand", "draw_visual")]
        if not hand:
            missing += 1
            continue
        this_window = Counter()
        for item in hand:
            if item.get("tile_id") not in (None, "", "UNKNOWN"):
                continue
            reason = item.get("identity_reason") or "unknown"
            tile = item.get("candidate_tile_id") or "UNKNOWN"
            this_window[(item["region_candidate"], reason, tile)] += 1
        unknown_counts[sum(this_window.values())] += 1
        if this_window:
            group = tuple(sorted({key[1] for key in this_window}))
            combinations[group] += 1
            reasons.update(group)
            candidates.update(this_window)
            affected.update(this_window.keys())
    return {
        "windows_without_hand_boxes": missing,
        "unknown_slots_per_window": {
            str(n): count for n, count in sorted(unknown_counts.items())
        },
        "reason_windows": dict(reasons.most_common()),
        "reason_combinations": [
            {"reasons": list(group), "windows": count}
            for group, count in combinations.most_common()
        ],
        "unconfirmed_candidates": [
            {"region": region, "reason": reason, "candidate": tile,
             "windows": count, "slots": candidates[(region, reason, tile)]}
            for (region, reason, tile), count in affected.most_common()
        ],
    }


def _completion_transitions(rows, public_rows):
    """Offline hand deltas only. Neither a pass nor a legal action is inferred."""
    def phase(row):
        return (row.get("hint") or {}).get("phase") if row.get("display_allowed") is True else None

    reviews = []
    for i, after in enumerate(rows[:-1]):

        if phase(after) != "PRE_DRAW" or phase(rows[i + 1]) != "PRE_DRAW":
            continue
        # Require two matching observations after the change. Allow up to two
        # unreadable transition windows, never crossing a known boundary.
        j = i - 1
        while j >= 0 and i - j <= 2 and not phase(rows[j]):
            j -= 1
        if j < 0 or phase(rows[j]) != "POST_DRAW_COMPLETE":
            continue
        before = rows[j]
        span = rows[j:i + 2]
        snapshots = [row.get("snapshot") or {} for row in span]
        first, last, check = snapshots[0], snapshots[-2], snapshots[-1]
        boundaries = [row.get("gold_hand_boundary") or {} for row in public_rows[j:i + 2]]
        if (any(b.get("reset_reason") == "sequential_hand" for b in boundaries[1:])
                or len({b["confirmed_hand"] for b in boundaries if b.get("confirmed_hand") is not None}) > 1):
            continue
        if any(not s.get("hand_trusted") or not s.get("gold_trusted")
               or not s.get("gold_tile") or not (s.get("meld_trusted") or [False])[0]
               or not s.get("melds") or not s.get("own_hand") for s in (first, last, check)):
            continue
        if any(s.get(k) != first.get(k) for s in snapshots
               for k in ("source_session", "stream_epoch")):
            continue
        if any(s.get("gold_tile") != first["gold_tile"] or s["melds"][0] != first["melds"][0]
               for s in (last, check)):
            continue
        times = [s.get("timestamp_seconds") for s in (first, last, check)]
        if not all(isinstance(t, (int, float)) and math.isfinite(t) for t in times):
            continue
        if not times[0] < times[1] < times[2] <= times[0] + 2:
            continue
        old, new = Counter(first["own_hand"]), Counter(last["own_hand"])
        delta = list((old - new).elements())
        if len(delta) != 1 or new - old or new != Counter(check["own_hand"]):
            continue
        from .current_snapshot_advisor import _structural_best_discards
        try:
            options = _structural_best_discards(tuple(first["own_hand"]),
                gold_tile=first["gold_tile"], open_melds=len(first["melds"][0]))
        except (ValueError, KeyError, TypeError, IndexError):
            continue
        reviews.append(dict(before_seconds=times[0], after_seconds=times[1],
                            missing_tile=delta[0], structural_candidates=[o.discard for o in options],
                            boundary_pending_seen=any(bool(row.get("hand_boundary_pending")) for row in span),
                            action_confirmed=False, safe_for_executor=False))
    return reviews


def _draw_gap_reviews(rows, public_rows):
    """Retrospective only. Never inject reconstructed tiles into runtime rows."""
    def stable(row):
        s = row.get("snapshot") or {}
        return (row.get("display_allowed") is True
                and (row.get("hint") or {}).get("phase") == "PRE_DRAW"
                and s.get("hand_trusted") and s.get("gold_trusted") and s.get("gold_tile")
                and s.get("own_hand") and s.get("melds") and (s.get("meld_trusted") or [False])[0])

    reviews = []
    for i in range(1, len(rows) - 3):
        if not stable(rows[i - 1]) or not stable(rows[i]) or rows[i + 1].get("display_allowed"):
            continue
        j = i + 1
        while j < len(rows) and not rows[j].get("display_allowed"):
            j += 1
        if j + 1 >= len(rows) or not stable(rows[j]) or not stable(rows[j + 1]):
            continue
        span = rows[i - 1:j + 2]
        snapshots = [r.get("snapshot") or {} for r in span]
        before, after = snapshots[1], snapshots[-2]
        times = [s.get("timestamp_seconds") for s in snapshots]
        if (not all(isinstance(t, (int, float)) and math.isfinite(t) for t in times)
                or times[-1] - times[0] > 4
                or not all(0 < b-a <= 1 for a, b in zip(times, times[1:]))):
            continue
        boundaries = [r.get("gold_hand_boundary") or {} for r in public_rows[i - 1:j + 2]]
        if (any(b.get("reset_reason") == "sequential_hand" for b in boundaries[1:])
                or len({b["confirmed_hand"] for b in boundaries if b.get("confirmed_hand") is not None}) > 1):
            continue
        if any(s.get("source_session") != before.get("source_session")
               or s.get("stream_epoch") != before.get("stream_epoch")
               or s.get("gold_tile") not in (None, before["gold_tile"])
               or (s.get("melds") and s["melds"][0] and s["melds"][0] != before["melds"][0])
               for s in snapshots):
            continue
        fixed = (snapshots[0], before, after, snapshots[-1])
        if any(s["melds"][0] != before["melds"][0] for s in fixed):
            continue
        old, new = Counter(before["own_hand"]), Counter(after["own_hand"])
        removed, added = list((old-new).elements()), list((new-old).elements())
        if (len(removed) != 1 or len(added) != 1 or old != Counter(fixed[0]["own_hand"])
                or new != Counter(fixed[-1]["own_hand"])):
            continue
        # An isolated unidentified draw must precede any unreadable motion.
        gaps = 0
        motion = False
        matching_draw_seen = False
        for row in rows[i+1:j]:
            tiles = (row.get("snapshot") or {}).get("own_hand")
            if not tiles and gaps and row.get("geometry_untrusted"):
                motion = True
                continue
            # A shifted sample may see the full hand once during the lift.
            # It can corroborate the delta but cannot replace either endpoint.
            if (gaps and not motion and tiles and not row.get("geometry_untrusted")
                    and (row.get("diagnostics") or {}).get("primary_advice_blocker") == "stability"
                    and Counter(tiles) == old + Counter(added)):
                matching_draw_seen = True
                continue
            if (motion or matching_draw_seen or not isolated_draw_gap(tiles, (row.get("identity_observations") or {}).get("components"))
                    or Counter(tiles[:-1]) != old):
                break
            gaps += 1
        else:
            if not gaps:
                continue
            from .current_snapshot_advisor import _structural_best_discards
            try:
                choices = _structural_best_discards(tuple(before["own_hand"]) + (added[0],),
                    gold_tile=before["gold_tile"], open_melds=len(before["melds"][0]))
            except (ValueError, KeyError, TypeError, IndexError):
                continue
            reviews.append(dict(before_seconds=times[1], after_seconds=times[-2],
                                missing_tile=removed[0], added_tile=added[0], draw_gap_windows=gaps,
                                matching_draw_seen=matching_draw_seen,
                                hypothetical_discards=[c.discard for c in choices],
                                action_confirmed=False, safe_for_executor=False, display_allowed=False))
    return reviews


def summarize_video_test(runtime_rows, public_rows, source):
    runtime_rows = list(runtime_rows)
    public_rows = list(public_rows)
    runtime_summary = summarize_windows(runtime_rows)

    gold_counts = Counter()
    trusted_hand_windows = 0
    trusted_gold_windows = 0
    discard_windows = 0
    complete_windows = 0
    possible_pair_windows = 0
    possible_labels = Counter()
    for row in runtime_rows:
        snapshot = row.get("snapshot") or {}
        if snapshot.get("hand_trusted") and snapshot.get("own_hand"):
            trusted_hand_windows += 1
        if snapshot.get("gold_trusted") and snapshot.get("gold_tile"):
            trusted_gold_windows += 1
            gold_counts[snapshot["gold_tile"]] += 1
        hint = row.get("hint") or {}
        if row.get("display_allowed") is True and hint.get("phase") == "POST_DRAW_COMPLETE":
            complete_windows += 1
            if row.get("possible_action_pair") is True:
                possible_pair_windows += 1
                possible_labels[row.get("possible_action_label") or "UNKNOWN"] += 1
        if (
            row.get("display_allowed") is True
            and hint.get("phase") == "POST_DRAW"
            and hint.get("best_discards")
        ):
            discard_windows += 1

    hand_counts = Counter()
    score_counts = Counter()
    valid_public = 0
    public_errors = 0
    missing_ocr = 0
    wall_samples = wall_confirmed = 0
    sampled_public = 0
    reused_public = 0
    for row in public_rows:
        if row.get("sampled"):
            sampled_public += 1
            if row.get("read_scope") == "full_public":
                wall_samples += 1
                obs = row.get("observation") or {}
                if (not row.get("error") and obs.get("remaining_tiles") is not None
                        and not any(issue.startswith("remaining_") for issue in obs.get("issues") or ())):
                    wall_confirmed += 1
        if row.get("reused"):
            reused_public += 1
        if row.get("error"):
            public_errors += 1
            missing_ocr += str(row["error"]).startswith("OCRExecutableMissing:")
            continue
        observation = row.get("observation") or {}
        if observation and not observation.get("issues"):
            valid_public += 1
        hand = observation.get("hand_number")
        if hand is not None:
            hand_counts[str(hand)] += 1
        pair = observation.get("score_pair")
        if pair is not None:
            score_counts["/".join(str(value) for value in pair)] += 1

    accepted = sum(row.get("display_allowed") is True for row in runtime_rows)
    return {
        "schema_version": "hint_alpha_local_video_test_v0_1",
        "source": source,
        "development_only": True,
        "formal_promotion_evidence": False,
        "windows_capture_validated": False,
        "safe_for_executor": False,
        "identity_threshold": 0.82,
        "runtime": {
            "windows": len(runtime_rows),
            "accepted_windows": accepted,
            "blocked_windows": len(runtime_rows) - accepted,
            "trusted_hand_windows": trusted_hand_windows,
            "trusted_gold_windows": trusted_gold_windows,
            "discard_windows": discard_windows,
            "structure_complete_windows": complete_windows,
            "draw_gap_reviews": _draw_gap_reviews(runtime_rows, public_rows),
            "completion_hand_deltas": _completion_transitions(runtime_rows, public_rows),
            "complete_with_possible_action_pair": possible_pair_windows,
            "possible_action_labels": dict(possible_labels),
            "gold_tile_votes": dict(gold_counts.most_common()),
            **runtime_summary,
            "hand_rejections": summarize_hand_rejections(runtime_rows),
        },
        "public_state": {
            "windows": len(public_rows),
            "sampled_windows": sampled_public,
            "wall_samples": wall_samples,
            "wall_confirmed": wall_confirmed,
            "reused_windows": reused_public,
            "valid_windows": valid_public,
            "error_windows": public_errors,
            "missing_ocr_windows": missing_ocr,
            "hand_number_votes": dict(hand_counts.most_common()),
            "score_pair_votes_top_bottom": dict(score_counts.most_common()),
            "hand_boundary_pause_intervals": hand_boundary_pause_intervals(public_rows),
        },
    }


def installed_build_info():
    build_info = Path(sys.executable).parent.parent / "BUILD_INFO.json"
    try:
        build = json.loads(build_info.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        build = {}
    return build if isinstance(build, dict) else {}


def ocr_source():
    import shutil
    from workspace.vision.ocr_runtime import bundled_tesseract
    if bundled_tesseract():
        return "内置"
    return "系统" if shutil.which("tesseract") else "未找到"


def _runtime_environment():
    build = installed_build_info()
    return {
        "platform": platform.system(),
        "python": platform.python_version(),
        "opencv": getattr(sys.modules.get("cv2"), "__version__", None),
        "project_version": PROJECT_VERSION,
        "installer_build": build.get("build"),
        "ocr_source": ocr_source(),
        "bundled_ocr_version": (build.get("bundled_ocr") or {}).get("version"),
        "installer_commit": build.get("commit"),
        "main_head_at_installer_build": build.get("main_head_at_build"),
        "bundled_reference_version": build.get("reference_pack_version"),
        "bundled_reference_count": build.get("reference_pack_count"),
    }


def _window_diagnostics(runtime):
    components = (runtime.get("identity_observations") or {}).get("components") or ()
    hand = [item for item in components if item.get("region_candidate") in {"hand", "draw_visual"}]
    confirmed = sum(bool(item.get("tile_id")) and item["tile_id"] != "UNKNOWN"
                    for item in hand)
    return {
        "hand_boxes": len(hand),
        "hand_identities": confirmed,
        "hand_unknown": len(hand) - confirmed,
        "hand_rejection_reasons": dict(Counter(
            item.get("identity_reason") or "unknown"
            for item in hand if item.get("tile_id") in (None, "", "UNKNOWN")
        )),
        "primary_advice_blocker": (
            None if runtime["display_allowed"] else _primary_advice_blocker(runtime)
        ),
    }


def _upper_overlay_at_hand_gap(row, image):
    """Annotate large warm-colour areas only. Never infer a win or change trust."""
    if (row.get("display_allowed") is not False
            or (row.get("diagnostics") or {}).get("primary_advice_blocker") != "hand_identity"):
        return False
    try:
        from PIL import Image
        if not isinstance(image, Image.Image):
            return False
        w, h = image.size
        if w < 560 or abs(w / h - 2796 / 1290) > .04:
            return False
        box = (round(.30*w), round(.04*h), round(.70*w), round(.42*h))
        grid = image.crop(box).convert("RGB").resize((100, 50), Image.Resampling.BOX)
        pixels = grid.get_flattened_data() if hasattr(grid, "get_flattened_data") else grid.getdata()
        return sum(r > 180 and r - b > 100 and 75 < g < r for r, g, b in pixels) >= 250
    except (ImportError, OSError, ValueError):
        return False


def _draw_recheck(row):
    """Request fresh pixels only when the detached draw alone lacks an identity."""
    snapshot = row.get("snapshot") or {}
    return (not row.get("display_allowed") and not row.get("motion_recovery")
            and not row.get("geometry_untrusted")
            and (row.get("diagnostics") or {}).get("primary_advice_blocker") == "hand_identity"
            and isolated_draw_gap(snapshot.get("own_hand"),
                                  (row.get("identity_observations") or {}).get("components")))


def short_hand_gap(tiles, components, issues):
    """Request fresh pixels for a visible meld and a separate, identified draw."""
    if not tiles or len(tiles) not in (5, 8, 11, 14) or tiles[-1] in (None, "", "UNKNOWN"):
        return False
    if not {"live_hand_meld_waiting_confirmation", "hand_identity_unknown"}.intersection(issues or ()):
        return False
    regions = Counter(c.get("region_candidate") for c in components or ())
    return (regions["meld"] >= 3 and regions["hand"] == len(tiles) - 1
            and regions["draw_visual"] == 1 and not regions["unknown"])


def _short_hand_recheck(row):
    snapshot = row.get("snapshot") or {}
    return (row.get("display_allowed") is False and not row.get("motion_recovery")
            and row.get("geometry_untrusted") is False and snapshot.get("hand_trusted") is False
            and snapshot.get("gold_trusted") is True
            and (row.get("diagnostics") or {}).get("primary_advice_blocker") in ("stability", "hand_identity")
            and short_hand_gap(snapshot.get("own_hand"),
                               (row.get("identity_observations") or {}).get("components"),
                               (row.get("hint") or {}).get("issues")))


def _count_recheck(row):
    # A just-exposed meld may settle later than the concealed tiles.
    # Only request fresh pixels. Never infer a meld from the hand size.
    snapshot = row.get("snapshot") or {}
    return (not row.get("display_allowed") and not row.get("motion_recovery")
            and not row.get("geometry_untrusted")
            and snapshot.get("hand_trusted") is True
            and (row.get("diagnostics") or {}).get("primary_advice_blocker")
            == "concealed_hand_count")


def _recovery_burst(close, endpoint, previous, detector, session, cache, *, require_draw=False):
    """Check a fresh intermediate triplet without carrying advice across motion."""
    if len(close) != 2 or detector is None or previous is None:
        return None
    samples = (*close, endpoint)
    if [s[0] for s in samples] != list(range(endpoint[0]-2, endpoint[0]+1)):
        return None
    times = [previous, *(s[1] for s in samples)]
    if (not all(math.isfinite(t) for t in times)
            or not all(a < b for a, b in zip(times, times[1:]))
            or times[-1] - previous > .4):
        return None
    expected = None
    for sample in samples:
        frame, _, image = _rgb_sample(sample)
        key = (session, frame)
        if key not in cache:
            cache[key] = detector(image, frame=frame, session=session)
            while len(cache) > 12:
                cache.pop(next(iter(cache)))
        geometry = cache[key]
        counts = Counter(c.region_candidate for c in geometry.components)
        if (geometry.geometry_untrusted or counts['unknown'] or counts['draw_visual'] > 1
                or (require_draw and counts['draw_visual'] != 1)
                or counts['hand'] not in (4, 7, 10, 13, 16)
                or (expected is not None and counts != expected)):
            return None
        expected = counts
    return tuple(map(_rgb_sample, samples))


def _retry_layout(burst, nearby, session, detector, cache, close=()):
    """Choose one three-frame window before any stateful advice evaluation."""
    if len(nearby) != 2 or burst[-1][1] - burst[0][1] > 0.8:
        return burst
    retry = (*nearby, burst[-1])
    for axis in (0, 1):
        values = [burst[-2][axis], *(item[axis] for item in retry)]
        if not all(math.isfinite(v) for v in values) or not all(
                a < b for a, b in zip(values, values[1:])):
            return burst

    def signature(sample):
        frame, _, image = _rgb_sample(sample)
        key = (session, frame)
        if key not in cache:
            cache[key] = detector(image, frame=frame, session=session)
            while len(cache) > 12:
                cache.pop(next(iter(cache)))
        geometry = cache[key]
        if geometry.geometry_untrusted:
            return None
        return Counter(c.region_candidate for c in geometry.components)

    latest = signature(burst[-1])
    if not latest or latest["unknown"] or not latest["hand"]:
        return burst
    if all(signature(sample) == latest for sample in burst[:-1]):
        return burst
    if all(signature(sample) == latest for sample in nearby):
        return tuple(map(_rgb_sample, retry))
    endpoint = burst[-1][0]
    if len(close) == 2 and [item[0] for item in close] == [endpoint - 2, endpoint - 1]:
        if ((nearby[-1] is close[0] or nearby[-1][1] < close[0][1])
                and close[0][1] < close[1][1] < burst[-1][1]
                and all(signature(sample) == latest for sample in close)):
            return tuple(map(_rgb_sample, (*close, burst[-1])))
    return burst


def _replay_code_identity(expected_root=None):
    """Optionally pin local comparisons to a checkout before decoding video."""
    from hashlib import sha256 as digest

    root = Path(expected_root).resolve() if expected_root is not None else None
    hashes = {}
    for name in ("video_test", "replay_smoke", "runtime_pipeline"):
        module = sys.modules[f"{__package__}.{name}"]
        try:
            path = Path(module.__file__).resolve()
            if root is not None and path != (root / "workspace" / "hint_alpha" / f"{name}.py").resolve():
                raise ValueError(f"Replay module outside expected checkout: {name}")
            hashes[name] = digest(path.read_bytes()).hexdigest()
        except (OSError, TypeError, AttributeError):
            if root is not None:
                raise ValueError(f"Cannot verify replay module: {name}") from None
            # A packaged Windows build need not ship Python source.
            hashes[name] = None
    return hashes


def _hand_identity_gaps(rows):
    """Count unresolved slots after trial confirmation, separately from raw rejects."""
    gaps = Counter()
    for row in rows:
        if (row.get("diagnostics") or {}).get("primary_advice_blocker") != "hand_identity":
            continue
        tiles = (row.get("snapshot") or {}).get("own_hand") or ()
        missing = sum(tile in (None, "", "UNKNOWN") for tile in tiles)
        gaps[str(missing) if tiles else "unavailable"] += 1
    return dict(gaps)


def possible_action_pair(image):
    """Visual cue only: red control beside dark teal text control on 2796:1290 UI.

    Never identifies the action, its legality, or the absence of an action.
    """
    try:
        from PIL import Image
        if not isinstance(image, Image.Image):
            return False
        w, h = image.size
        if w < 560 or abs(w / h - 2796 / 1290) > .04:
            return False

        def patch(x, y, side):
            box = (round(x*w/560), round(y*h/258),
                   round((x+side)*w/560), round((y+side)*h/258))
            crop = image.crop(box).convert("RGB").resize((side, side), Image.Resampling.BOX)
            return crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else list(crop.getdata())

        left = patch(384, 160, 32)
        if sum(r > 120 and r-g > 65 and r-b > 55 for r, g, b in left) < 510:
            return False
        right = patch(438, 162, 26)
        letters = sum(min(rgb) > 140 for rgb in right)
        return (12 <= letters <= 120
                and sum(max(r, g, b) < 85 and g-r >= 20 for r, g, b in right) >= 225)
    except (ImportError, OSError, AttributeError, TypeError, ValueError):
        return False


def _glyph(image, box, shape):
    from PIL import Image
    w, h = image.size
    x, y, x1, y1 = box
    crop = image.crop((round(x*w/560), round(y*h/258), round(x1*w/560), round(y1*h/258)))
    channel = crop.convert('RGB').getchannel('G' if x < 420 else 'R')
    grid = channel.resize(shape, Image.Resampling.BOX)
    return tuple(grid.resize((shape[0], 1), Image.Resampling.BOX).tobytes() +
                 grid.resize((1, shape[1]), Image.Resampling.BOX).tobytes())


def _similarity(a, b):
    ma, mb = sum(a)/len(a), sum(b)/len(b)
    da, db = [x-ma for x in a], [x-mb for x in b]
    scale = (sum(x*x for x in da)*sum(y*y for y in db))**.5
    return sum(x*y for x,y in zip(da,db))/scale if scale else 0.


def _control_features(im):
    return _glyph(im,(383,165,417,187),(12,8)),_glyph(im,(440,164,462,186),(8,8))


# Axis averages from two labelled development frames (hand 2). The features
# describe text strokes, not tile identities or legal moves.
_ZIMO = (113,126,93,113,36,68,107,69,91,112,100,77,68,85,100,112,97,107,80,87)
_YOUJIN = (86,83,89,105,108,37,45,66,119,111,79,80,70,92,87,110,95,85,78,54)
_PASS = (17,64,32,41,66,79,22,13,26,43,67,57,40,33,52,14)


def _classify_controls(left, right):
    if _similarity(right, _PASS) < .86:
        return None
    zimo, youjin = _similarity(left, _ZIMO), _similarity(left, _YOUJIN)
    if max(zimo, youjin) < .86 or abs(zimo - youjin) < .25:
        return None
    return "自摸" if zimo > youjin else "游金"


def action_pair_label(image):
    """Call only after the control shape/colour check, never infer a pass."""
    try:
        return _classify_controls(*_control_features(image))
    except (ImportError, OSError, AttributeError, TypeError, ValueError):
        return None


def central_action_overlay(image):
    """Veto manual review during large gold action effects, without inferring a win."""
    from PIL import Image
    w, h = image.size
    region = image.crop((round(226*w/560), round(146*h/258),
                         round(334*w/560), round(207*h/258)))
    grid = region.convert("RGB").resize((54, 30), Image.Resampling.BOX)
    pixels = grid.get_flattened_data() if hasattr(grid, "get_flattened_data") else grid.getdata()
    # Large lettering covers much more of the region than tile markings.
    return sum(r > 180 and r-b > 100 and 75 < g < r for r, g, b in pixels) >= 160


def control_area_clear(image):
    """Require visible table felt where both controls were, not just a failed match."""
    try:
        from PIL import Image
        if not isinstance(image, Image.Image):
            return False
        w, h = image.size
        if w < 560 or abs(w / h - 2796 / 1290) > .04:
            return False
        for x in (400, 451):
            box = (round((x-10)*w/560), round(165*h/258),
                   round((x+10)*w/560), round(184*h/258))
            crop = image.crop(box).convert("RGB").resize((10, 10), Image.Resampling.BOX)
            pixels = crop.get_flattened_data() if hasattr(crop, "get_flattened_data") else crop.getdata()
            if sum(g-r > 35 and b-r > 35 and g > 55 for r, g, b in pixels) < 90:
                return False
        return True
    except (ImportError, OSError, AttributeError, TypeError, ValueError):
        return False


def completion_message(pair, label=None):
    if pair and label in ("自摸", "游金"):
        return f"牌型结构已完成，画面疑似显示「{label} / 过」。请核对游戏按钮，暂不建议弃牌。"
    if pair:
        return "牌型结构已完成，疑似出现操作按钮。请核对自摸、游金或过，暂不建议弃牌。"
    return "牌型结构已完成，能否胡牌请以游戏按钮为准。若已选择“过”，请核对当前手牌。"


def isolated_draw_gap(tiles, components):
    """Only the separate draw is unresolved. Never infer a flower or tile ID."""
    if not tiles or len(tiles) not in (5, 8, 11, 14, 17):
        return False
    regions = [c.get("region_candidate") for c in components or ()
               if c.get("region_candidate") in ("hand", "draw_visual")]
    missing = (None, "", "UNKNOWN")
    return (regions == ["hand"] * (len(tiles) - 1) + ["draw_visual"]
            and tiles[-1] in missing and all(t not in missing for t in tiles[:-1]))


def _gap_strip(row, image, destination):
    """Only write detected bottom-row tile faces, never a full screenshot."""
    from PIL import Image, ImageDraw

    tiles = row["snapshot"]["own_hand"]
    components = (row.get("identity_observations") or {}).get("components") or ()
    boxes = [item.get("pixel_bbox") for item in components
             if item.get("region_candidate") in {"hand", "draw_visual"}]
    if not 1 <= len(boxes) == len(tiles) <= 17:
        return False
    strip = Image.new("RGB", (96 * len(boxes), 120), "#17212c")
    draw = ImageDraw.Draw(strip)
    for index, (box, tile) in enumerate(zip(boxes, tiles)):
        if not box or len(box) != 4:
            return False
        x, y, w, h = box
        if not (0 <= x < x+w <= image.width and .65*image.height <= y < y+h <= image.height
                and w <= .1*image.width and h <= .3*image.height):
            return False
        face = image.crop((x, y, x+w, y+h))
        face.thumbnail((90, 112))
        left = index * 96
        strip.paste(face, (left + (96-face.width)//2, (120-face.height)//2))
        if tile in (None, "", "UNKNOWN"):
            draw.rectangle((left, 0, left+95, 119), outline="#ff5533", width=3)
    destination.parent.mkdir(parents=True, exist_ok=True)
    strip.save(destination, format="PNG")
    return True


def _record_gap(episodes, rows, image, output_path):
    row = rows[-1]
    if (row.get("diagnostics") or {}).get("primary_advice_blocker") != "hand_identity":
        return
    tiles = (row.get("snapshot") or {}).get("own_hand") or ()
    slots = [i for i, tile in enumerate(tiles, 1) if tile in (None, "", "UNKNOWN")]
    if not slots or not row.get("frames") or not row.get("source_seconds"):
        return
    frame, seconds = row["frames"][-1], row["source_seconds"][-1]
    previous = episodes[-1] if episodes else None
    if (previous and previous["last_window"] == len(rows)-1
            and previous["tile_count"] == len(tiles)
            and previous["end_seconds"] < seconds <= previous["end_seconds"] + 1):
        previous.update(last_window=len(rows), end_frame=frame, end_seconds=seconds,
                        peak_missing=max(previous["peak_missing"], len(slots)))
        if (len(previous.get("draw_followups", ())) >= 2 or not isolated_draw_gap(
                tiles, (row.get("identity_observations") or {}).get("components"))):
            return
        episode = dict(frame=frame, seconds=seconds)
        previous.setdefault("draw_followups", []).append(episode)
        key = "tile_strip"
    else:
        episode = dict(first_window=len(rows), last_window=len(rows), tile_count=len(tiles),
                       start_frame=frame, end_frame=frame, start_seconds=seconds,
                       end_seconds=seconds, first_missing_slots=slots, peak_missing=len(slots))
        episodes.append(episode)
        key = "first_tile_strip"
    # Include unsuccessful writes in the same fixed per-video budget.
    if output_path is None or len(episodes) > 12 or sum(
            1 + len(item.get("draw_followups", ())) for item in episodes) > 12:
        return
    try:
        dest = Path(output_path).with_suffix(f".hand-gap-{frame}.png")
        if _gap_strip(row, image, dest):
            episode[key] = dest.name
    except Exception as exc:
        # Optional diagnostics must never suppress the replay report.
        episode["strip_error"] = type(exc).__name__


def run_video_test(
    path,
    *,
    dataset_root,
    start_seconds=0.0,
    duration_seconds=0.0,
    sample_interval_seconds=None,
    output_path=None,
    source_session=None,
    public_reader=None,
    stop_event=None,
    on_window=None,
    reference_packet=None,
    manual_gold_by_hand=None,
    retry_layout=True,
    expected_code_root=None,
):
    """Run original video pixels through Runtime Vision and PublicState OCR."""
    manual_gold_by_hand = dict(manual_gold_by_hand or {})
    if manual_gold_by_hand:
        from huian._legacy import env
        if reference_packet is None or any(
            type(hand) is not int or not 1 <= hand <= 8 or tile not in env.BASE_TILES
            for hand, tile in manual_gold_by_hand.items()
        ):
            raise ValueError("Manual replay gold requires trial references and valid hand/tile pairs")
    run_started = time.perf_counter()
    path = Path(path)
    code_identity = _replay_code_identity(expected_code_root)
    source = probe_video(path)
    source["replay_module_sha256"] = code_identity
    if sample_interval_seconds is None:
        sample_interval_seconds = automatic_sample_interval(
            source, reference_trial=reference_packet is not None,
        )
    digest = sha256(path)
    session = source_session or "local-video-" + digest[:16]
    source.update(
        {
            "sha256": digest,
            "session": session,
            "session_binding": (
                "explicit_original_session"
                if source_session
                else "sha_derived_no_match_exclusion_claim"
            ),
            "start_seconds": float(start_seconds),
            "requested_duration_seconds": float(duration_seconds),
            "sample_interval_seconds": float(sample_interval_seconds),
            "recognition_mode": "reference_trial" if reference_packet is not None else "standard",
            "ocr_interval_seconds": REPLAY_OCR_INTERVAL_SECONDS,
        }
    )

    if manual_gold_by_hand:
        source["manual_gold_by_hand"] = {str(k): v for k, v in manual_gold_by_hand.items()}
        source["manual_gold_applied"] = []
    ocr_caches = ()
    if public_reader is None:
        from workspace.vision.tiles_v0_1.public_state_reader import PublicStateReader
        from workspace.vision.tiles_v0_1.public_state_scores import TesseractCLIBackend

        score_cache = ReplayOCRCache(TesseractCLIBackend())
        status_cache = ReplayOCRCache(TesseractCLIBackend(whitelist="0123456789/"))
        ocr_caches = (score_cache, status_cache)
        public_reader = PublicStateReader(
            score_backend=score_cache, status_backend=status_cache, stop_on_score_majority=True,
        )

    runtime_resources = None
    geometry_cache = {}
    gold_cache = {}
    replay_advice_kwargs = {}
    pixel_hashes = ReplayPixelHashes()
    retry_counts = Counter()
    if reference_packet is not None:
        from .runtime_pipeline import RuntimeAdvicePipeline
        from .live_snapshot_stability import LiveSnapshotStability
        replay_advice_kwargs['pipeline'] = RuntimeAdvicePipeline(
            stability_tracker=LiveSnapshotStability(),
            allow_unvalidated_hand_sources=True,
        )
        source['advice_policy'] = 'reference_trial_stateful_within_burst_identity_confirmation'
        source['gold_hand_boundary_policy'] = 'fresh_public_two_vote_initial_or_sequential_before_advice'
        source['hand_boundary_memory_policy'] = 'pause_before_opening_and_identity_updates'
        source['hand_boundary_ocr_retry'] = 'each_runtime_window_while_unresolved'
        source['initial_hand_ocr_retry'] = 'fresh_hand_only_while_unconfirmed'
        replay_advice_kwargs['confirm_with_prior'] = True
        source['runtime_window_stride'] = 2
        source['runtime_launch_interval_seconds'] = 2 * sample_interval_seconds


    def replay_runtime_reader(
        images,
        root,
        *,
        frame_ids=None,
        session=None,
        confidence_threshold=0.82,
        identity_frame_id=None,
    ):
        # Load optional Vision dependencies only when the reader is invoked.
        # Mocked replay orchestration must remain usable in core-only installs.
        from workspace.vision.tiles_runtime_v0_2.runtime_reader import (
            prepare_runtime_resources,
            read_stable_frames,
        )

        nonlocal runtime_resources
        if runtime_resources is None:
            runtime_resources = prepare_runtime_resources(dataset_root, session)
            if reference_packet is not None:
                from .replay_references import apply_replay_references
                runtime_resources, source['reference_packet'] = apply_replay_references(
                    runtime_resources, reference_packet)
        return read_stable_frames(
            images,
            root,
            frame_ids=frame_ids,
            session=session,
            confidence_threshold=confidence_threshold,
            resources=runtime_resources,
            geometry_cache=geometry_cache,
            gold_cache=gold_cache,
            immutable_rgb=True,
            identity_frame_id=identity_frame_id,
        )

    window = deque(maxlen=3)
    previous_captured = None
    last_processed_frame = None
    candidate_windows = 0
    gap_episodes = []
    runtime_rows = []
    public_rows = []
    previous_public = None
    last_public_row = None
    last_public_attempt = None
    last_ocr_seconds = float("-inf")
    gold_hand_number = None
    timeline_accumulator = VideoTimelineAccumulator(source)

    decode_error = None
    close_samples = deque(maxlen=2)
    nearby = deque(maxlen=2) if reference_packet is not None and retry_layout else None
    def recovery_requested():
        # A probe never cancels the regular midpoint confirmation.
        if runtime_rows and runtime_rows[-1].get("layout_draw_recheck") == "early":
            return True
        if runtime_rows and (_count_recheck(runtime_rows[-1]) or _draw_recheck(runtime_rows[-1])
                             or _short_hand_recheck(runtime_rows[-1])):
            return True
        return bool(runtime_rows and runtime_rows[-1].get('geometry_untrusted')
                    and 'layout_not_stable_across_frames' in (runtime_rows[-1].get('geometry_issues') or ()))

    samples = iter_video_samples(
        path,
        start_seconds=start_seconds,
        duration_seconds=duration_seconds,
        sample_interval_seconds=sample_interval_seconds,
        stop_event=stop_event,
        **({"retry_counts": retry_counts, "retry_samples": nearby, "close_samples": close_samples,
            "recovery_requested": recovery_requested,
            "layout_requested": lambda: _layout_probe(runtime_rows)} if nearby is not None else {}),
    )
    while True:
        try:
            sample = next(samples)
        except StopIteration:
            break
        except VideoDecodeError as exc:
            if not runtime_rows:
                raise
            decode_error = {
                "frame_index": exc.frame_index,
                "message": str(exc),
                "last_processed_frame": last_processed_frame,
                "last_processed_seconds": previous_captured,
            }
            break
        layout_triplet = isinstance(sample, _LayoutTriplet)
        if layout_triplet:
            if not runtime_resources or not _layout_probe(runtime_rows):
                continue
            burst = _recovery_burst(sample[:2], sample[-1], previous_captured,
                                    runtime_resources.get("geometry_detector"), session, geometry_cache,
                                    require_draw=True)
            if burst is None:
                continue
            intermediate = True
        else:
            window.append(sample)
            if len(window) < 3:
                continue
            candidate_windows += 1
            intermediate = reference_packet is not None and candidate_windows % 2 == 0
            if intermediate:
                if nearby is None or not recovery_requested() or not runtime_resources:
                    continue
                burst = _recovery_burst(close_samples, sample, previous_captured,
                                        runtime_resources.get("geometry_detector"), session, geometry_cache,
                                        require_draw=_short_hand_recheck(runtime_rows[-1]))
                if burst is None:
                    continue
            else:
                burst = tuple(window)
        current_seconds = burst[-1][1]
        # Retry fresh two-frame OCR during an unresolved hand transition.
        # Stable hands retain the normal interval; no reused OCR authorizes reset.
        boundary_pending = (
            reference_packet is not None
            and public_hand_boundary_pending(gold_hand_number, SimpleNamespace(
                **((last_public_attempt or {}).get('observation') or {})))
        )
        regular_ocr_due = (
            last_public_row is None
            or current_seconds - last_ocr_seconds >= REPLAY_OCR_INTERVAL_SECONDS
        )
        # Confirm the initial index while the opening indicator is still clear,
        # so a later full OCR read does not reset already acquired Gold mid-hand.
        initial_hand_pending = reference_packet is not None and gold_hand_number is None
        hand_retry_due = boundary_pending or initial_hand_pending
        hand_only_retry = (hand_retry_due and not regular_ocr_due
                           and callable(getattr(public_reader, 'read_hand_window', None)))
        ocr_due = hand_only_retry or boundary_pending or regular_ocr_due
        if ocr_due:
            ocr_started = time.perf_counter()
            try:
                # Two fresh nearby frames retain the 2-vote PublicState gate
                # while avoiding OCR of the same overlapping frame three times.
                read_public = (public_reader.read_hand_window if hand_only_retry
                               else public_reader.read_window)
                public = read_public(
                    tuple(item[2] for item in burst[-2:]),
                    previous=previous_public,
                    minimum_votes=2,
                )
                previous_public = public.observation
                public_row = {
                    "frames": [item[0] for item in burst[-2:]],
                    "source_seconds": [item[1] for item in burst[-2:]],
                    "sampled": True,
                    "reused": False,
                    "observation": {
                        **asdict(public.observation),
                        "score_pair": (
                            list(public.observation.score_pair)
                            if public.observation.score_pair is not None
                            else None
                        ),
                    },
                }
                last_public_row = public_row
            except Exception as exc:
                public_row = {
                    "frames": [item[0] for item in burst[-2:]],
                    "source_seconds": [item[1] for item in burst[-2:]],
                    "sampled": True,
                    "reused": False,
                    "error": f"{type(exc).__name__}: {exc}",
                }
            last_public_attempt = public_row
            public_row["read_scope"] = "hand_only_retry" if hand_only_retry else "full_public"
            if not hand_only_retry:
                last_ocr_seconds = current_seconds
            public_row["elapsed_ms"] = round(
                (time.perf_counter() - ocr_started) * 1000, 3,
            )
        elif last_public_row is not None:
            public_row = {
                "frames": [item[0] for item in burst],
                "source_seconds": [item[1] for item in burst],
                "sampled": False,
                "reused": True,
                "elapsed_ms": 0.0,
                "observation": dict(last_public_row.get("observation") or {}),
            }
        else:
            public_row = {
                "frames": [item[0] for item in burst],
                "source_seconds": [item[1] for item in burst],
                "sampled": False,
                "reused": False,
                "skipped": True,
            }
        if reference_packet is not None:
            previous_gold_hand = gold_hand_number
            attempt_observation = SimpleNamespace(
                **((last_public_attempt or {}).get("observation") or {})
            )
            reset_reason = None
            # Only fresh, confirmed OCR may reset Gold before advice.
            if public_row.get("sampled") and confirmed_public_hand_boundary(
                gold_hand_number, attempt_observation,
            ):
                reset_reason = "initial_hand" if gold_hand_number is None else "sequential_hand"
                replay_advice_kwargs["pipeline"].reset()
                gold_hand_number = attempt_observation.hand_number
                if gold_hand_number in manual_gold_by_hand:
                    replay_advice_kwargs["pipeline"].select_manual_gold(
                        manual_gold_by_hand[gold_hand_number], source_session=session,
                        stream_epoch=0,
                    )
                    source["manual_gold_applied"].append(gold_hand_number)
                previous_captured = None

            # Pause before either identity read can update opening memory.
            pending = public_hand_boundary_pending(gold_hand_number, attempt_observation)
            replay_advice_kwargs["pipeline"].hand_boundary_pending = pending
            replay_advice_kwargs["pipeline"].continuity.observe(attempt_observation, pending)
            observed_hand = getattr(attempt_observation, "hand_number", None)
            hand_votes = getattr(attempt_observation, "hand_votes", 0)
            pause_reason = None
            if pending:
                if (last_public_attempt or {}).get("error"):
                    pause_reason = "ocr_error"
                elif "hand_unreadable" in getattr(attempt_observation, "issues", ()):
                    pause_reason = "hand_unreadable"
                elif not confirmed_public_hand_boundary(None, attempt_observation):
                    pause_reason = "hand_not_confirmed"
                else:
                    pause_reason = "unexpected_hand"
            public_row["gold_hand_boundary"] = {
                "previous_confirmed_hand": previous_gold_hand,
                "confirmed_hand": gold_hand_number,
                "reset_reason": reset_reason,
                "pending": pending,
                "pause_reason": pause_reason,
                "last_observed_hand": observed_hand,
                "last_hand_votes": hand_votes,
            }

        original_burst = burst
        if (not intermediate and nearby and runtime_resources is not None and reference_packet is not None
                and (not pending or replay_advice_kwargs["pipeline"].continuity.unreadable)):
            detector = runtime_resources.get("geometry_detector")
            if detector is not None:
                burst = _retry_layout(burst, nearby, session, detector, geometry_cache, close_samples)
        runtime = evaluate_burst(
            burst,
            session=session,
            dataset_root=dataset_root,
            reader=replay_runtime_reader,
            pixel_hashes_for=pixel_hashes,
            **({**replay_advice_kwargs, "previous_captured": previous_captured} if reference_packet is not None else {}),
        )
        if intermediate:
            runtime["motion_recovery"] = True
            if layout_triplet:
                runtime["layout_draw_recheck"] = _layout_probe(runtime_rows)
            elif _count_recheck(runtime_rows[-1]):
                runtime["count_recheck"] = True
            elif _draw_recheck(runtime_rows[-1]):
                runtime["draw_recheck"] = True
            elif _short_hand_recheck(runtime_rows[-1]):
                runtime["short_hand_recheck"] = True
        if burst is not original_burst:
            runtime["layout_retry_original_frames"] = [s[0] for s in original_burst]
        previous_captured = burst[-1][1]
        last_processed_frame = burst[-1][0]
        if reference_packet is not None:
            from .theoretical_discards import explain_theoretical_discards
            try:
                details = explain_theoretical_discards(runtime)
                if details is not None:
                    runtime['theoretical_discard_details'] = details
            except (ValueError, KeyError, TypeError) as exc:
                # Auxiliary explanations must not replace the accepted hint.
                runtime['theoretical_discard_error'] = f'{type(exc).__name__}: {exc}'
        runtime_rows.append(runtime)

        # A newly readable hand must not expose advice with the previous
        # hand's carried Gold while fresh OCR cannot confirm the boundary.
        if (reference_packet is not None and pending
                and replay_advice_kwargs["pipeline"].continuity.basic and runtime["display_allowed"]):
            runtime["basic_without_hand_number"] = True
            runtime.pop("theoretical_discard_details", None)
        elif reference_packet is not None and replay_advice_kwargs['pipeline'].hand_boundary_pending:
            runtime['hand_boundary_pending'] = True
            runtime['display_allowed'] = False
            runtime['hint'] = {
                **runtime['hint'], 'status': 'BLOCKED', 'allowed': False,
                'phase': None, 'shanten': None, 'best_discards': [],
                'effective_tiles': [],
                'issues': list(dict.fromkeys((*runtime['hint'].get('issues', ()),
                                             'replay_hand_boundary_unconfirmed'))),
            }
            runtime.pop('theoretical_discard_details', None)

        if (runtime.get("display_allowed") is True
                and (runtime.get("hint") or {}).get("phase") == "POST_DRAW_COMPLETE"):
            runtime["possible_action_pair"] = possible_action_pair(burst[-1][2])
            pair = runtime["possible_action_pair"]
            label = action_pair_label(burst[-1][2]) if pair else None
            runtime["possible_action_label"] = label
            runtime["completion_message"] = completion_message(pair, label)
        runtime["diagnostics"] = _window_diagnostics(runtime)
        if _upper_overlay_at_hand_gap(runtime, burst[-1][2]):
            runtime["diagnostics"]["upper_warm_overlay"] = True
        _record_gap(gap_episodes, runtime_rows, burst[-1][2], output_path)
        public_rows.append(public_row)
        timeline_started = time.perf_counter()
        new_timeline_events = timeline_accumulator.observe(runtime, public_row)
        runtime.setdefault("timings_ms", {})["timeline"] = round(
            (time.perf_counter() - timeline_started) * 1000, 3,
        )

        if on_window is not None:
            on_window(
                {
                    "window_index": len(runtime_rows),
                    "last_frame": burst[-1][0],
                    "source_seconds": burst[-1][1],
                    "runtime": runtime,
                    "public_state": public_row,
                    "timeline_events": list(new_timeline_events),
                    "timeline_lines": [
                        render_video_timeline_event(event)
                        for event in new_timeline_events
                    ],
                    "timeline_event_count": len(timeline_accumulator.events),
                    "preview": burst[-1][2],
                }
            )

        if stop_event is not None and stop_event.is_set():
            break

    if not runtime_rows:
        raise ValueError("Selected range contains fewer than three sampled frames")

    result = summarize_video_test(runtime_rows, public_rows, source)
    result["runtime"]["hand_identity_upper_overlay_windows"] = sum(
        row["diagnostics"].get("upper_warm_overlay") is True for row in runtime_rows)
    result["runtime"]["hand_identity_episodes"] = gap_episodes
    result["runtime"]["hand_identity_windows_by_missing_tiles"] = _hand_identity_gaps(runtime_rows)
    if reference_packet is not None:
        result["runtime"]["basic_without_hand_number_windows"] = sum(
            row.get("basic_without_hand_number", False) for row in runtime_rows
        )
    if nearby is not None:
        recovery = [row for row in runtime_rows if row.get("motion_recovery")]
        layout_checks = [row for row in recovery if row.get("layout_draw_recheck")]
        result["runtime"]["layout_draw_windows"] = len(layout_checks)
        result["runtime"]["layout_draw_discard_windows"] = sum(
            row.get("display_allowed") is True and (row.get("hint") or {}).get("phase") == "POST_DRAW"
            and bool(row["hint"].get("best_discards")) for row in layout_checks)
        short_checks = [row for row in recovery if row.get("short_hand_recheck")]
        result["runtime"]["short_hand_recheck_windows"] = len(short_checks)
        result["runtime"]["short_hand_recheck_discard_windows"] = sum(
            row.get("display_allowed") is True and (row.get("hint") or {}).get("phase") == "POST_DRAW"
            and bool(row["hint"].get("best_discards")) for row in short_checks)
        draw_checks = [row for row in recovery if row.get("draw_recheck")]
        result["runtime"]["draw_recheck_windows"] = len(draw_checks)
        result["runtime"]["draw_recheck_discard_windows"] = sum(
            row.get("display_allowed") is True and (row.get("hint") or {}).get("phase") == "POST_DRAW"
            and bool(row["hint"].get("best_discards")) for row in draw_checks)
        source["motion_recovery_interval_seconds"] = sample_interval_seconds
        result["runtime"]["motion_recovery_windows"] = len(recovery)
        result["runtime"]["motion_recovery_advice_windows"] = sum(
            row["display_allowed"] for row in recovery)
        recovered = [row for row in runtime_rows if "layout_retry_original_frames" in row]
        result["runtime"]["layout_retry_windows"] = len(recovered)
        result["runtime"]["layout_retry_advice_windows"] = sum(
            row.get("display_allowed") is True for row in recovered
        )
    timeline = timeline_accumulator.to_dict()
    result["timeline"] = timeline
    recording_end = source["duration_seconds"]
    selected_end = (
        min(float(start_seconds) + float(duration_seconds), recording_end)
        if float(duration_seconds)
        else recording_end
    )
    result["replay_coverage"] = {
        "selected_start_seconds": float(start_seconds),
        "selected_end_seconds": selected_end,
        "last_processed_frame": last_processed_frame,
        "last_processed_seconds": previous_captured,
    }
    result["stopped_early"] = bool(stop_event is not None and stop_event.is_set())
    if decode_error is not None:
        result["decode_error"] = decode_error
    result["generated_unix_time"] = time.time()
    result["rows"] = runtime_rows
    result["runtime_environment"] = _runtime_environment()
    result["public_rows"] = public_rows
    result["performance"] = {
        "clock": "wall_time_not_source_time",
        "total_elapsed_ms": round((time.perf_counter() - run_started) * 1000, 3),
        "retry_frames": retry_counts["retry_frames"],
        "retry_rgb_skipped": retry_counts["retry_frames"] - retry_counts["retry_converted"],
        "pixel_hash_cache_hits": pixel_hashes.hits,
        "pixel_hash_computations": pixel_hashes.misses,
        "pixel_hash_ms": round(sum((r.get("timings_ms") or {}).get("pixel_hashing", 0)
                                   for r in runtime_rows), 3),
        "runtime_total_ms": round(sum(row.get("elapsed_ms", 0.0) for row in runtime_rows), 3),
        "ocr_total_ms": round(sum(row.get("elapsed_ms", 0.0) for row in public_rows), 3),
        "ocr_calls": sum(row.get("sampled") is True for row in public_rows),
        "ocr_reused_windows": sum(row.get("reused") is True for row in public_rows),
        "note": "Total also includes source probing, hashing, decoding and callbacks; stage times do not establish live latency or accuracy.",
    }

    if ocr_caches:
        result["performance"]["ocr_crop_cache_hits"] = sum(cache.hits for cache in ocr_caches)
        result["performance"]["ocr_backend_calls"] = sum(cache.misses for cache in ocr_caches)

    if output_path is not None:
        output_path = Path(output_path)
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        timeline_json = output_path.with_suffix(".timeline.json")
        timeline_text = output_path.with_suffix(".timeline.txt")
        timeline_json.write_text(
            json.dumps(timeline, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        timeline_text.write_text(
            "\n".join(render_video_timeline(timeline)) + "\n",
            encoding="utf-8",
        )
        summary_path = output_path.with_suffix(".summary.json")
        summary = {key: value for key, value in result.items()
                   if key not in {"rows", "public_rows", "timeline", "source"}}
        summary["source"] = {key: value for key, value in source.items() if key != "path"}
        summary["timeline_event_count"] = len(timeline.get("events", ()))
        summary_path.write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        result["summary_path"] = str(summary_path)
        result["report_path"] = str(output_path)
        result["timeline_json_path"] = str(timeline_json)
        result["timeline_text_path"] = str(timeline_text)

    return result
