"""Compare observed events within stable step and causal-parent scopes."""
from collections import defaultdict, deque
import json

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


def signature(event):
    return (event['kind'], event['name'],
            json.dumps(normalize(event['payload']), sort_keys=True, separators=(',', ':')))


def assign_siblings(group, baseline):
    """Match unchanged observable calls before using start details or order."""
    assigned = {}
    available = {i: (start, full) for i, start, full in baseline}
    for field in (2, 1):  # Full call first, then normalized start only.
        by_signature = defaultdict(deque)
        for slot, sigs in available.items():
            by_signature[sigs[field - 1]].append(slot)
        for cid, start, full in group:
            if cid in assigned:
                continue
            matches = by_signature[(start, full)[field - 1]]
            if matches:
                slot = matches.popleft()
                assigned[cid] = slot
                del available[slot]
    remaining = iter(available)
    next_slot = max((slot for slot, _, _ in baseline), default=0)
    for cid, _, _ in group:
        if cid not in assigned:
            slot = next(remaining, None)
            if slot is None:
                next_slot += 1
                slot = next_slot
            assigned[cid] = slot
    return assigned


def index_events(events, reference, *, baseline=False):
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

    # Assign all repeated siblings together so scheduler order does not take
    # precedence over observable call content. Run-local IDs only link events.
    def parent_for(event):
        parent = link(event, 'parent_call_id')
        return parent if parent in starts or parent is None else ('unknown-parent',)

    def base_for(event):
        return (event['kind'].split('.', 1)[0], *identity(event))

    siblings = defaultdict(list)
    for cid, event in starts.items():
        siblings[(parent_for(event), base_for(event))].append(cid)
    call_events = defaultdict(list)
    for e in observed:
        cid = link(e, 'call_id')
        if cid in starts:
            call_events[cid].append(e)
    paths, slots = {}, {}

    def assign_group(cid, parent_path):
        event = starts[cid]
        base = base_for(event)
        group = siblings[(parent_for(event), base)]
        key = (parent_path, base)
        recorded = reference.get(key, ())
        # A unique call on each side aligns even when its arguments or output changed.
        # Record details for a baseline singleton too: the candidate may add a sibling.
        if len(group) == 1 and not baseline and len(recorded) == 1:
            slots[cid] = recorded[0][0]
            return
        records = [(member, signature(starts[member]),
                    tuple(signature(e) for e in call_events[member])) for member in group]
        if baseline:
            reference[key] = [(i, start, full) for i, (_, start, full) in enumerate(records, 1)]
            slots.update((member, i) for i, (member, _, _) in enumerate(records, 1))
        else:
            slots.update(assign_siblings(records, recorded))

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
            if member not in slots:
                assign_group(member, parent_path)
            parent_path = (*parent_path, (*base_for(starts[member]), slots[member]))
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
    reference = {}
    a = index_events(left.events, reference, baseline=True)
    b = index_events(right.events, reference)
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
                alignment='semantic step and parent path, repeated siblings by observed content first; not semantic equivalence',
                ignored_fields=sorted(IGNORED), warning='First observed divergence is not proof of root cause.')
