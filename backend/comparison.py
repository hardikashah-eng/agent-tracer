"""Compare observed events within stable step and causal-parent scopes."""
from collections import defaultdict

IGNORED = {'request_id', 'call_id', 'parent_call_id', 'timestamp', 'ts'}
START_KINDS = {'agent.start', 'agent.before', 'tool.before', 'llm.before'}


def normalize(value):
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items() if k not in IGNORED}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def identity(event):
    step = event['payload'].get('step_id')
    return ('step', step) if isinstance(step, str) and step else ('name', event['name'])


def link(event, key):
    value = event.get(key) or event['payload'].get(key)
    return value if isinstance(value, str) and value else None


def index_events(events):
    observed = [e for e in events if not e['kind'].startswith('debug.')]
    starts = {}
    collisions = set()
    for e in observed:
        cid = link(e, 'call_id')
        if cid and e['kind'] in START_KINDS:
            if cid in starts:
                collisions.add(cid)
            starts[cid] = e
    for cid in collisions:
        del starts[cid]

    # Paths are constructed from parent identities rather than run-local call IDs.
    # Reserve occurrence fallback for identical steps under identical parents.
    next_call = defaultdict(int)
    paths = {}

    def path_for(cid):
        if cid in paths:
            return paths[cid]
        chain, visiting = [], set()
        while cid in starts and cid not in paths:
            if cid in visiting:
                # Malformed cycles have no trustworthy parent identity.
                return None
            visiting.add(cid)
            chain.append(cid)
            cid = link(starts[cid], 'parent_call_id')
        parent_path = paths.get(cid, () if cid is None else (('unknown-parent',),))
        for member in reversed(chain):
            event = starts[member]
            base = (event['kind'].split('.', 1)[0], *identity(event))
            counter = (parent_path, base)
            next_call[counter] += 1
            parent_path = (*parent_path, (*base, next_call[counter]))
            paths[member] = parent_path
        return parent_path

    for cid in starts:
        path_for(cid)
    counts = defaultdict(int)
    indexed = {}
    for e in observed:
        cid, parent = (link(e, key) for key in ('call_id', 'parent_call_id'))
        scope = paths.get(cid) or paths.get(parent)
        # Same semantic step and call scope can align regardless of interleaving.
        # If there is no captured scope, use stable step/name occurrence order.
        key = (scope, e['kind'], identity(e))
        counts[key] += 1
        indexed[(*key, counts[key])] = e
    return indexed


def compare(left, right):
    a, b = index_events(left.events), index_events(right.events)
    differences = []
    # Baseline order keeps "first divergence" stable, including when the
    # candidate scheduler has interleaved sibling calls differently.
    keys = dict.fromkeys([*a, *b])
    for key in keys:
        x, y = a.get(key), b.get(key)
        if x is not None and y is not None and x['name'] == y['name'] and normalize(x['payload']) == normalize(y['payload']):
            continue
        scope, kind, (_, label), occurrence = key
        step = [*('/'.join(str(p) for p in component) for component in (scope or ())), kind, label, occurrence]
        differences.append(dict(step=step, baseline_seq=x['seq'] if x else None,
                                candidate_seq=y['seq'] if y else None,
                                type='changed' if x and y else 'missing' if x else 'added',
                                baseline=x, candidate=y))
    # Without a causal scope or a stable step, lexical names do not prove that
    # a reordered pair was independent. Keep the old conservative signal.
    def unlinked(index, other):
        return [k for k in index if k in other and k[0] is None and k[2][0] == 'name']
    serial_a, serial_b = unlinked(a, b), unlinked(b, a)
    if serial_a != serial_b:
        key_a, key_b = next((x, y) for x, y in zip(serial_a, serial_b) if x != y)
        x, y = a[key_a], b[key_b]
        differences.append(dict(step=[key_a[1], key_a[2][1], key_a[3]], baseline_seq=x['seq'],
                                candidate_seq=y['seq'], type='reordered', baseline=x, candidate=y))
    return dict(baseline_id=left.id, candidate_id=right.id, differences=differences,
                first_divergence=differences[0] if differences else None,
                metadata_differences={k: [left.metadata.get(k), right.metadata.get(k)] for k in left.metadata.keys() | right.metadata.keys() if left.metadata.get(k) != right.metadata.get(k)},
                alignment='semantic step and parent path, with occurrence fallback; not semantic equivalence',
                ignored_fields=sorted(IGNORED), warning='First observed divergence is not proof of root cause.')
