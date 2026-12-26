"""Explicit read-only structural trial of high-score, single-source identities.

Raw Runtime rejection records remain unchanged. This is not source validation
and must never authorize public counts, danger, actions or classifier promotion.
"""
import math
from numbers import Real
from huian._legacy import env


def _valid_score(value, minimum):
    return (isinstance(value, Real) and not isinstance(value, bool)
            and math.isfinite(value) and minimum <= value <= 1)


def _current_indicator(report):
    frames = report.get("frames") or ()
    reads = report.get("gold_identity_observations") or ()
    if (report.get("geometry_untrusted", True) or not isinstance(frames, (tuple, list))
            or not isinstance(reads, (tuple, list)) or not 3 <= len(frames) <= 5
            or any(isinstance(f, bool) or not isinstance(f, (int, str)) for f in frames)
            or len(set(frames)) != len(frames) or len(reads) != len(frames)
            or not all(isinstance(o, dict) for o in reads)
            or [o.get("frame") for o in reads] != list(frames)):
        return None
    gold = [c for c in report.get("components", ())
            if isinstance(c, dict) and c.get("region_candidate") == "gold"]
    if len(gold) != 1 or gold[0].get("frame") not in frames:
        return None
    tile = gold[0].get("tile_id")
    if tile in env.BASE_TILES and all(
            o.get("tile_id") == tile and o.get("identity_reason") == "accepted"
            and _valid_score(o.get("tile_confidence"), .82)
            for o in (*reads, gold[0])):
        return gold[0]
    return None


def _matching_ink(item, indicator):
    ink = item.get("trial_concealed_ink")
    if (not indicator or not isinstance(ink, dict) or item.get("gold_skin") is not True
            or not _valid_score(item.get("tile_confidence"), 0)
            or item.get("frame") != indicator["frame"]
            or item.get("identity_reason") not in {
                "below_confidence_threshold", "class_missing_real_gold_skin_example"}
            or ink.get("tile") != indicator["tile_id"]
            or item.get("candidate_tile_id") != ink.get("tile")
            or ink.get("tile") not in ({f"{s}{i}" for s in ("S", "P") for i in range(1, 10)}
                                       | {"E", "SOUTH", "W", "N", "R", "G", "B"})):
        return False
    best, second, rival = (ink.get(k) for k in ("score", "second", "rival"))
    return (all(_valid_score(v, 0) for v in (best, second, rival))
            and best >= .95 and .82 <= second <= best and best - rival >= .10)


def _badged_draw(item):
    ink = item.get('trial_badged_draw')
    if (not isinstance(ink, dict) or item.get('region_candidate') != 'draw_visual'
            or item.get('gold_skin') is not False
            or item.get('identity_reason') != 'below_confidence_threshold'
            or not _valid_score(item.get('tile_confidence'), 0) or item['tile_confidence'] >= .82
            or ink.get('tile') != item.get('candidate_tile_id')
            or ink.get('tile') not in {f'P{i}' for i in range(1, 10)}):
        return False
    best, second, rival = (ink.get(k) for k in ('score', 'second', 'rival'))
    return (all(_valid_score(v, 0) for v in (best, second, rival))
            and .88 <= second <= best and best - rival >= .12)


def trial_hand_report(report):
    indicator = _current_indicator(report)
    components, used = [], []
    for item in report.get('components', ()):
        if not isinstance(item, dict):
            components.append(item)
            continue
        changed = dict(item)
        score = item.get('tile_confidence')
        matched = _matching_ink(item, indicator)
        highlight = item.get('trial_highlight')
        highlighted = (isinstance(highlight, dict) and item.get('region_candidate') == 'hand'
                       and item.get('gold_skin') is False
                       and item.get('identity_reason') == 'below_confidence_threshold'
                       and _valid_score(score, 0) and score < .82
                       and highlight.get('tile') == item.get('candidate_tile_id')
                       and _valid_score(highlight.get('score'), .82))
        badged = _badged_draw(item)
        if badged:
            score = item['trial_badged_draw']['score']
        if highlighted:
            score = highlight['score']
        if matched:
            score = item["trial_concealed_ink"]["score"]
        source_only = item.get('identity_reason') == 'class_not_cross_session_validated_in_region'
        referenced_gold_skin = (
            item.get('identity_reason') == 'class_missing_real_gold_skin_example'
            and item.get('gold_skin') is True
            and item.get('concealed_gold_reference_supported') is True)
        if (item.get('region_candidate') in {'hand', 'draw_visual'}
                and (source_only or referenced_gold_skin or matched or highlighted or badged)
                and item.get('tile_id') == 'UNKNOWN'
                and item.get('candidate_tile_id') in env.BASE_TILES
                and not isinstance(score, bool) and isinstance(score, Real)
                and math.isfinite(score) and 0.82 <= score <= 1.):
            changed.update(tile_id=item['candidate_tile_id'], identity_reason='accepted',
                           original_identity_reason=item['identity_reason'])
            if badged:
                changed.update(original_template_score=item['tile_confidence'],
                               tile_confidence=score, trial_source="badged_draw")
            if highlighted:
                changed.update(original_template_score=item['tile_confidence'],
                               tile_confidence=score, trial_source="orange_highlight")
            if matched:
                changed.update(original_template_score=item.get("tile_confidence"),
                               tile_confidence=score, trial_source="concealed_ink")
            used.append(item['candidate_tile_id'])
        components.append(changed)
    if not used:
        return report, ()
    concealed = [c for c in components if isinstance(c, dict) and c.get('region_candidate') in {'hand', 'draw_visual'}]
    copied = dict(report, components=components,
        all_concealed_tile_ids_trusted=bool(concealed) and all(
            c.get('tile_id') in env.BASE_TILES and c.get('identity_reason') == 'accepted'
            for c in concealed))
    return copied, tuple(used)
