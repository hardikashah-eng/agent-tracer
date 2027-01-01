"""compare() must align events whose step_id is not hashable (dict or list payload values)."""
from types import SimpleNamespace

from backend.comparison import compare
from backend.trace_mcp import compare_sessions


def _event(seq, step_id, result='ok', kind='tool.after', name='search'):
    payload = {'result': result}
    if step_id is not None:
        payload['step_id'] = step_id
    return dict(seq=seq, kind=kind, name=name, payload=payload)


def _session(sid, events):
    return SimpleNamespace(id=sid, metadata={}, events=events)


def test_dict_step_id_identical_sessions_have_no_differences():
    left = _session('a', [_event(1, {'phase': 'plan', 'n': 1})])
    right = _session('b', [_event(1, {'n': 1, 'phase': 'plan'})])  # same value, other key order
    report = compare(left, right)
    assert report['differences'] == []
    assert report['first_divergence'] is None


def test_list_step_id_changed_payload_is_reported():
    left = _session('a', [_event(1, ['plan', 1], result='ok')])
    right = _session('b', [_event(1, ['plan', 1], result='different')])
    report = compare(left, right)
    assert [d['type'] for d in report['differences']] == ['changed']
    assert report['differences'][0]['step'][0] == 'tool.after'


def test_distinct_dict_step_ids_do_not_align():
    left = _session('a', [_event(1, {'step': 1})])
    right = _session('b', [_event(1, {'step': 2})])
    diffs = compare(left, right)['differences']
    assert len(diffs) == 1
    assert diffs[0]['baseline']['payload']['step_id'] == {'step': 1}
    assert diffs[0]['candidate']['payload']['step_id'] == {'step': 2}


def test_string_and_int_step_ids_keep_their_exact_keys():
    left = _session('a', [_event(1, 'evaluate'), _event(2, 7), _event(3, None)])
    right = _session('b', [_event(1, 'evaluate'), _event(2, 7), _event(3, None, result='x')])
    diffs = compare(left, right)['differences']
    assert [d['step'] for d in diffs] == [['tool.after', 'search', 1]]


def test_step_key_leaves_hashable_values_untouched():
    from backend.comparison import step_key
    assert step_key('evaluate') == 'evaluate' and step_key(7) == 7 and step_key(None) is None
    assert step_key({'b': 2, 'a': 1}) == step_key({'a': 1, 'b': 2})


def test_trace_mcp_compare_sessions_accepts_dict_step_id():
    bodies = {
        'base': {'id': 'base', 'events': [_event(1, {'a': 1})], 'metadata': {}},
        'cand': {'id': 'cand', 'events': [_event(1, {'a': 1}, result='other')], 'metadata': {}},
    }
    reader = SimpleNamespace(get=lambda sid: bodies[sid])
    out = compare_sessions(reader, {'baseline': 'base', 'candidate': 'cand'})
    assert out['differences_total'] == 1
    assert out['differences'][0]['type'] == 'changed'
