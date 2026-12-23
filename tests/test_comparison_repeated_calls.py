"""compare() must not let one extra repeated call shift every later call of the same tool."""
from types import SimpleNamespace

from backend.comparison import compare


def ev(seq, kind, name, **payload):
    return {'seq': seq, 'kind': kind, 'name': name, 'payload': payload}


def session(sid, events):
    return SimpleNamespace(id=sid, events=events, metadata={})


def fetches(*urls, start=1):
    return [ev(start + i, 'tool.call', 'fetch', url=u) for i, u in enumerate(urls)]


def summary(report):
    return [(d['type'], d['baseline_seq'], d['candidate_seq']) for d in report['differences']]


def test_extra_early_call_is_one_added_step():
    base = session('a', fetches('u1', 'u2', 'u3') + [ev(4, 'llm.call', 'answer', text='x')])
    cand = session('b', fetches('u1', 'retry', 'u2', 'u3') + [ev(5, 'llm.call', 'answer', text='x')])
    report = compare(base, cand)
    assert summary(report) == [('added', None, 2)]
    assert report['first_divergence']['candidate']['payload']['url'] == 'retry'


def test_dropped_early_call_is_one_missing_step():
    base = session('a', fetches('u1', 'u2', 'u3', 'u4'))
    cand = session('b', fetches('u1', 'u3', 'u4'))
    assert summary(compare(base, cand)) == [('missing', 2, None)]


def test_extra_call_and_later_real_change_are_both_reported_correctly():
    base = session('a', fetches('u1', 'u2', 'u3'))
    cand = session('b', fetches('u1', 'retry', 'u2', 'u3-changed'))
    diffs = compare(base, cand)['differences']
    assert [(d['type'], d['baseline_seq'], d['candidate_seq']) for d in diffs] == [
        ('added', None, 2), ('changed', 3, 4)]
    assert diffs[1]['baseline']['payload']['url'] == 'u3'
    assert diffs[1]['candidate']['payload']['url'] == 'u3-changed'


def test_ignored_ids_still_do_not_count_as_changes():
    base = session('a', [ev(1, 'tool.call', 'fetch', url='u1', call_id='c1'),
                         ev(2, 'tool.call', 'fetch', url='u2', call_id='c2')])
    cand = session('b', [ev(1, 'tool.call', 'fetch', url='u0', call_id='x0'),
                         ev(2, 'tool.call', 'fetch', url='u1', call_id='x1'),
                         ev(3, 'tool.call', 'fetch', url='u2', call_id='x2')])
    assert summary(compare(base, cand)) == [('added', None, 1)]


def test_payload_with_mixed_key_types_does_not_crash():
    base = session('a', [ev(1, 'tool.call', 'f', data={1: 'a', 'b': 2})])
    cand = session('b', [ev(1, 'tool.call', 'f', data={1: 'a', 'b': 3})])
    assert summary(compare(base, cand)) == [('changed', 1, 1)]
