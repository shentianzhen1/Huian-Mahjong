"""Offline structural explanations; never estimates unseen remaining copies."""
from .discard_priority import structural_efficiency


def explain_theoretical_discards(row):
    if not row.get('display_allowed') or row.get('hint', {}).get('phase') != 'POST_DRAW':
        return None
    snapshot = row['snapshot']
    choices = []
    for candidate in row['hint']['best_discards']:
        discard = candidate['discard']
        _, types, _ = structural_efficiency(
            tuple(sorted(snapshot['own_hand'])), snapshot['gold_tile'], len(snapshot['melds'][0]), discard)
        choices.append({'discard': discard,
            'theoretical_effective_types': list(types),
            'theoretical_type_count': len(types)})
    return {'candidates': choices, 'remaining_copies_unknown': True,
        'public_remainders_used': False, 'strategy_ranking': False,
        'scope': 'Structural possibilities excluding concealed copies and the proposed discard; unknown public and meld identities are not estimated.',
        'development_only': True, 'safe_for_executor': False}
