"""Read-only opened-Gold trial; raw source-rejection records remain unchanged."""
import math
from numbers import Real
from huian._legacy import env

_REASONS = {'class_not_cross_session_validated_in_region', 'class_missing_real_gold_skin_example'}


def _with_ink(item):
    if item.get('identity_reason') == 'trial_dot_ink':
        return {}  # Internal marker cannot be supplied by a raw observation.
    ink = item.get('trial_dot_ink')
    raw = item.get('tile_confidence')
    if (not isinstance(ink, dict) or isinstance(raw, bool) or not isinstance(raw, Real)
            or not 0 <= raw < .82 or item.get('tile_id') != 'UNKNOWN'
            or item.get('identity_reason') != 'below_confidence_threshold'
            or ink.get('tile') != item.get('candidate_tile_id')
            or ink.get('tile') not in {f'P{i}' for i in range(1, 10)}):
        return item
    best, second, rival = (ink.get(k) for k in ('score', 'second', 'rival'))
    if not all(isinstance(v, Real) and not isinstance(v, bool)
               and math.isfinite(v) and 0 <= v <= 1 for v in (best, second, rival)):
        return item
    if not (.88 <= best and .82 <= second <= best and best - rival >= .10):
        return item
    return dict(item, tile_confidence=best, identity_reason='trial_dot_ink',
                original_template_score=item.get('tile_confidence'))


def trial_opened_gold_report(report):
    observations = report.get('gold_identity_observations', ())
    frames = report.get('frames', ())
    if (report.get('geometry_untrusted', True) or len(observations) < 3
            or len(set(frames)) != len(frames)):
        return report, ()
    changed_observations, used = [], []
    for item in observations:
        item = _with_ink(item)
        score = item.get('tile_confidence')
        tile = item.get('candidate_tile_id')
        if (isinstance(item.get('frame'), bool) or item.get('frame') not in frames or tile not in env.BASE_TILES
                or (item.get('opened_gold_reference_supported') is not True and item.get('identity_reason') != 'trial_dot_ink')
                or isinstance(score, bool) or not isinstance(score, Real)
                or not math.isfinite(score) or not .82 <= score <= 1.):
            return report, ()
        changed = dict(item)
        if item.get('tile_id') == 'UNKNOWN' and item.get('identity_reason') in _REASONS | {'trial_dot_ink'}:
            changed.update(tile_id=tile, identity_reason='accepted',
                           original_identity_reason=item['identity_reason'])
            used.append(tile)
        elif item.get('tile_id') != tile or item.get('identity_reason') != 'accepted':
            return report, ()
        changed_observations.append(changed)
    if (not used or len({o['frame'] for o in changed_observations}) < 3
            or len({o['tile_id'] for o in changed_observations}) != 1):
        return report, ()
    tile = changed_observations[0]['tile_id']
    components = []
    gold_count = 0
    for item in report.get('components', ()):
        changed = dict(item)
        if item.get('region_candidate') == 'gold':
            item = _with_ink(item)
            changed = dict(item)
            gold_count += 1
            score = item.get('tile_confidence')
            if (item.get('candidate_tile_id') != tile
                    or item.get('frame') not in frames
                    or isinstance(item.get('frame'), bool)
                    or isinstance(score, bool) or not isinstance(score, Real)
                    or not math.isfinite(score) or not .82 <= score <= 1.
                    or (item.get('opened_gold_reference_supported') is not True and item.get('identity_reason') != 'trial_dot_ink')):
                return report, ()
            if item.get('tile_id') == 'UNKNOWN' and item.get('identity_reason') in _REASONS | {'trial_dot_ink'}:
                changed.update(tile_id=tile, identity_reason='accepted',
                               original_identity_reason=item['identity_reason'])
            elif item.get('tile_id') != tile or item.get('identity_reason') != 'accepted':
                return report, ()
        components.append(changed)
    if gold_count != 1:
        return report, ()
    return dict(report, components=components,
                gold_identity_observations=changed_observations), tuple(used)
