"""Read-only tie break on the existing minimum-shanten frontier."""
from functools import lru_cache

from huian._legacy import env
from workspace.ai import analyze_effective_tiles


@lru_cache(maxsize=512)
def structural_efficiency(hand, gold, meld_count, discard):
    reduced = list(hand)
    reduced.remove(discard)
    result = analyze_effective_tiles(
        tuple(reduced), gold_tile=gold, open_melds=meld_count, visible_tiles=(discard,))
    # Immutable data only. Public identities are unavailable in structural mode.
    return result.shanten, tuple(t.tile for t in result.effective_tiles), result.total_live_copies


def priority_text(hand, gold, melds, options):
    """Use no inferred state, hand number, public count or strategy score."""
    if not hand or gold not in env.BASE_TILES or not melds or not options:
        return ""
    try:
        hand = tuple(sorted(hand))
        scores = {}
        levels = set()
        for tile, level in options:
            if tile not in hand or tile in scores or tile not in env.BASE_TILES:
                return ""
            actual, types, ceiling = structural_efficiency(hand, gold, len(melds[0]), tile)
            if actual != level or not types:
                return ""
            levels.add(level)
            scores[tile] = (len(types), ceiling)
        if len(levels) != 1:
            return ""
    except (KeyError, IndexError, ValueError, TypeError):
        return ""
    best = max(scores.values())
    leaders = [env.CN[t] for t in scores if scores[t] == best]
    rest = [env.CN[t] for t in sorted(scores, key=scores.get, reverse=True) if scores[t] != best]
    label = "并列" if len(leaders) > 1 else ("优先打" if rest else "可打")
    reason = f"打后 {actual} 向听 · 理论进张 {best[0]} 种，最多 {best[1]} 张"
    if rest:
        reason += " · " + ("同种数下张数上限更高" if any(
            score[0] == best[0] and score != best for score in scores.values()) else "进张种类更多")
    return f"{label} {'、'.join(leaders)}  |  {reason}" + ("  |  备选 " + "、".join(rest) if rest else "")


def live_priority(advisory):
    hint = advisory.hint
    if (not advisory.display_allowed or not hint.allowed or hint.phase != "POST_DRAW"
            or getattr(hint, "visible_remainders_used", False)):
        return ""
    snapshot = getattr(advisory, "snapshot", None)
    if not getattr(snapshot, "hand_trusted", False) or not getattr(snapshot, "gold_trusted", False):
        return ""
    return priority_text(snapshot.own_hand, snapshot.gold_tile, snapshot.melds,
                         [(x.discard, x.shanten) for x in hint.best_discards])
