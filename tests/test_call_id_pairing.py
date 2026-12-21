"""build_trace pairs an end event with its own start, never with an open call that has another call_id."""
from backend.advisor.model import build_trace


def _ev(seq, kind, name, cid=None, **payload):
    e = {'seq': seq, 'kind': kind, 'name': name, 'payload': payload}
    if cid is not None:
        e['call_id'] = cid
    return e


def test_unmatched_call_id_does_not_steal_another_open_call():
    events = [
        _ev(1, 'tool.before', 'search', 'a', arguments={'q': 'A'}),
        _ev(2, 'tool.after', 'search', 'lost-start', result='R-orphan'),
        _ev(3, 'tool.after', 'search', 'a', result='R-A'),
    ]
    (call,) = build_trace('s', events).tool_calls
    assert call.arguments == {'q': 'A'}
    assert call.result == 'R-A'
    assert (call.seq, call.end_seq) == (1, 3)


def test_unmatched_error_does_not_mark_another_call_failed():
    events = [
        _ev(1, 'tool.before', 'deploy', 'a', arguments={'env': 'dev'}),
        _ev(2, 'tool.error', 'deploy', 'zzz', error='timeout 30s'),
        _ev(3, 'tool.after', 'deploy', 'a', result='ok'),
    ]
    (call,) = build_trace('s', events).tool_calls
    assert call.ok is True
    assert call.error_class is None
    assert call.end_seq == 3


def test_unmatched_llm_end_does_not_steal_open_llm_call():
    events = [
        _ev(1, 'llm.before', 'chat', 'm1'),
        _ev(2, 'llm.after', 'chat', 'm0', usage={'input_tokens': 999, 'output_tokens': 1}),
        _ev(3, 'llm.after', 'chat', 'm1', usage={'input_tokens': 10, 'output_tokens': 5}),
    ]
    (llm,) = build_trace('s', events).llm_calls
    assert (llm.input_tokens, llm.output_tokens) == (10, 5)


def test_call_id_end_still_pairs_with_start_that_had_no_call_id():
    events = [
        _ev(1, 'tool.before', 'search', 'a', arguments={'q': 'A'}),
        _ev(2, 'tool.before', 'search', None, arguments={'q': 'B'}),
        _ev(3, 'tool.after', 'search', 'only-on-end', result='R-B'),
        _ev(4, 'tool.after', 'search', 'a', result='R-A'),
    ]
    calls = {c.arguments['q']: c for c in build_trace('s', events).tool_calls}
    assert calls['A'].result == 'R-A'
    assert calls['B'].result == 'R-B'


def test_end_without_call_id_keeps_fifo_pairing():
    events = [
        _ev(1, 'tool.before', 'search', 'a', arguments={'q': 'A'}),
        _ev(2, 'tool.before', 'search', 'b', arguments={'q': 'B'}),
        _ev(3, 'tool.after', 'search', None, result='R-first'),
        _ev(4, 'tool.after', 'search', 'b', result='R-B'),
    ]
    calls = {c.arguments['q']: c for c in build_trace('s', events).tool_calls}
    assert calls['A'].result == 'R-first'
    assert calls['B'].result == 'R-B'


def test_out_of_order_matching_call_ids():
    events = [
        _ev(1, 'tool.before', 'search', 'a', arguments={'q': 'A'}),
        _ev(2, 'tool.before', 'search', 'b', arguments={'q': 'B'}),
        _ev(3, 'tool.after', 'search', 'b', result='R-B'),
        _ev(4, 'tool.after', 'search', 'a', result='R-A'),
    ]
    calls = {c.arguments['q']: c for c in build_trace('s', events).tool_calls}
    assert calls['A'].result == 'R-A' and calls['B'].result == 'R-B'
