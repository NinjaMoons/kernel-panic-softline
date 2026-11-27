"""Select one unresolved condition using verified candidate assessments."""


def choose_clarification(assessments):
    if type(assessments) is not list:
        return None

    keys = ('platform', 'seats', 'devices', 'term_months', 'license_kind')
    supported = dict.fromkeys(keys, 0)
    unresolved = dict.fromkeys(keys, 0)

    for candidate in assessments:
        if type(candidate) is not dict:
            continue
        conditions = candidate.get('conditions')
        if type(conditions) is not list:
            continue
        seen = {}
        for condition in conditions:
            if type(condition) is not dict:
                continue
            key = condition.get('key')
            status = condition.get('status')
            if type(key) is not str or key not in keys:
                continue
            if type(status) is not str or status not in ('supported', 'unknown', 'contradicted'):
                continue
            # Only count support if all recognized entries for this key agree on it.
            seen[key] = seen.get(key, True) and status == 'supported'
        for key, is_supported in seen.items():
            if is_supported:
                supported[key] += 1
            else:
                unresolved[key] += 1

    best = None
    best_rank = (False, 0)
    for key in keys:
        if unresolved[key]:
            rank = (supported[key] > 0, unresolved[key])
            if rank > best_rank:
                best, best_rank = key, rank
    return best
