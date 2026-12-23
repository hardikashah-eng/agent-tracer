"""Align by explicit step identity, falling back to kind/name occurrence."""
from collections import defaultdict
from difflib import SequenceMatcher
from itertools import zip_longest
from json import dumps as _json_dumps

IGNORED = {'request_id', 'call_id', 'parent_call_id', 'timestamp', 'ts'}


def normalize(value):
    if isinstance(value, dict):
        return {k: normalize(v) for k, v in value.items() if k not in IGNORED}
    if isinstance(value, list):
        return [normalize(v) for v in value]
    return value


def compare(left, right):
    def indexed(events):
        counts = defaultdict(int)
        result = {}
        for e in events:
            if e['kind'].startswith('debug.'):
                continue
            identity = (e['kind'], e['payload'].get('step_id') or e['name'])
            counts[identity] += 1
            result[(*identity, counts[identity])] = e
        return result
    a, b = indexed(left.events), indexed(right.events)
    differences = []
    aligned = _align(a, b)
    for key_a, key_b in aligned:
        x, y = a.get(key_a), b.get(key_b)
        if key_a != key_b or x is None or y is None or normalize(x['payload']) != normalize(y['payload']):
            differences.append(dict(step=list(key_a or key_b), baseline_seq=x['seq'] if x else None,
                                    candidate_seq=y['seq'] if y else None,
                                    type='changed' if x and y else 'missing' if x else 'added',
                                    baseline=x, candidate=y))
    return dict(baseline_id=left.id, candidate_id=right.id, differences=differences,
                first_divergence=differences[0] if differences else None,
                metadata_differences={k: [left.metadata.get(k), right.metadata.get(k)] for k in left.metadata.keys() | right.metadata.keys() if left.metadata.get(k) != right.metadata.get(k)},
                alignment='step_id or kind/name occurrence; not semantic equivalence',
                ignored_fields=sorted(IGNORED), warning='First observed divergence is not proof of root cause.')


def _signature(key, event):
    """Step identity (kind, step_id/name, without the occurrence number) plus normalized payload."""
    payload = normalize(event['payload'])
    try:
        body = _json_dumps(payload, sort_keys=True, default=str)
    except (TypeError, ValueError):  # e.g. dict keys of mixed types
        body = repr(payload)
    return (*key[:-1], body)


def _align(a, b):
    """Pair baseline and candidate steps for reporting; identical steps are left out.

    Occurrence numbers alone cannot align repeated calls: one extra ``fetch`` early in a run
    shifts every later ``fetch`` by one. So identical steps (same identity, same normalized
    payload) are matched first, wherever they sit, and only the steps between those anchors
    are paired by identity: same kind and step_id/name is a changed step, the rest are
    added, missing, or paired in order as before.
    """
    keys_a, keys_b = list(a), list(b)
    sig_a = [_signature(k, a[k]) for k in keys_a]
    sig_b = [_signature(k, b[k]) for k in keys_b]
    aligned = []
    for tag, i, j, k, l in SequenceMatcher(a=sig_a, b=sig_b, autojunk=False).get_opcodes():
        if tag == 'equal':
            continue
        block_a, block_b = keys_a[i:j], keys_b[k:l]
        ids_a, ids_b = [key[:-1] for key in block_a], [key[:-1] for key in block_b]
        for tag2, i2, j2, k2, l2 in SequenceMatcher(a=ids_a, b=ids_b, autojunk=False).get_opcodes():
            for key_a, key_b in zip_longest(block_a[i2:j2], block_b[k2:l2]):
                if key_a is not None and key_b is not None and \
                        _signature(key_a, a[key_a]) == _signature(key_b, b[key_b]):
                    continue
                aligned.append((key_a, key_b))
    return aligned
