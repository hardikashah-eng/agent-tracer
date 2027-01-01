"""An end event without a call_id finishes the call it belongs to, in the tracer and the usage report."""
from backend.tracer import Tracer
from backend.usage import load_prices, session_usage

PRICES = load_prices({'models': [{'match': '^gpt-x', 'input': 1.0, 'output': 2.0}]})


def ev(seq, kind, name, payload=None, call_id=None, ts=None):
    return {'seq': seq, 'ts': float(seq) if ts is None else ts, 'kind': kind, 'name': name,
            'call_id': call_id, 'parent_call_id': None, 'payload': payload or {}}


def _pairs(report):
    return [(c['start_seq'], c['end_seq']) for c in report['calls']]


def test_end_without_call_id_finishes_a_start_that_has_one():
    events = [
        ev(1, 'llm.before', 'chat', {'model': 'gpt-x'}, call_id='a', ts=10.0),
        ev(2, 'llm.after', 'chat', {'usage': {'input_tokens': 1000, 'output_tokens': 500}}, ts=12.5),
    ]
    report = session_usage(events, PRICES)
    (call,) = report['calls']
    assert (call['start_seq'], call['end_seq'], call['open']) == (1, 2, False)
    assert call['model'] == 'gpt-x'
    assert call['cost_source'] == 'inferred'
    assert report['totals']['cost_usd'] == 0.002
    assert call['duration_ms'] == 2500.0
    assert report['unpriced_models'] == []


def test_concurrent_same_name_calls_recorded_by_the_tracer_pair_in_order():
    tracer = Tracer()
    s = tracer.create()
    tracer.emit(s, 'llm.before', 'chat', {'model': 'gpt-x'})
    tracer.emit(s, 'llm.before', 'chat', {'model': 'gpt-x'})
    tracer.emit(s, 'llm.after', 'chat', {'usage': {'input_tokens': 100, 'output_tokens': 10}})
    tracer.emit(s, 'llm.after', 'chat', {'usage': {'input_tokens': 300, 'output_tokens': 30}})
    report = session_usage(s.events, PRICES)
    assert _pairs(report) == [(1, 3), (2, 4)]
    assert report['totals']['calls'] == 2
    assert report['totals']['cost_usd'] == round((400 * 1.0 + 40 * 2.0) / 1_000_000, 6)
    assert not any(c['open'] for c in report['calls'])


def test_end_without_call_id_prefers_a_start_without_one():
    events = [
        ev(1, 'tool.before', 'search', call_id='a'),
        ev(2, 'tool.before', 'search'),
        ev(3, 'tool.after', 'search', {'result': 'for the id-less start'}),
        ev(4, 'tool.after', 'search', {'result': 'for a'}, call_id='a'),
    ]
    assert _pairs(session_usage(events)) == [(1, 4), (2, 3)]


def test_later_end_with_the_taken_id_does_not_overwrite_the_pairing():
    events = [
        ev(1, 'tool.before', 'search', call_id='a'),
        ev(2, 'tool.error', 'search', {'error': 'timeout'}),
        ev(3, 'tool.after', 'search', {'result': 'ok'}, call_id='a'),
    ]
    report = session_usage(events)
    assert _pairs(report) == [(1, 2), (None, 3)]
    assert report['calls'][0]['failed'] is True


def test_end_with_unknown_call_id_still_does_not_take_another_call():
    events = [
        ev(1, 'tool.before', 'search', call_id='a'),
        ev(2, 'tool.after', 'search', {'result': 'orphan'}, call_id='lost'),
    ]
    assert _pairs(session_usage(events)) == [(1, None), (None, 2)]


def test_tracer_stamps_and_clears_a_failed_end():
    tracer = Tracer()
    s = tracer.create()
    first = tracer.emit(s, 'tool.before', 'run', {})
    failed = tracer.emit(s, 'tool.failed', 'run', {'error': 'exit 1'})
    assert failed['call_id'] == first['call_id']
    assert s.pending_calls[('tool', 'run')] == []
    second = tracer.emit(s, 'tool.before', 'run', {})
    done = tracer.emit(s, 'tool.after', 'run', {'result': 'ok'})
    assert done['call_id'] == second['call_id']
    report = session_usage(s.events)
    assert _pairs(report) == [(1, 2), (3, 4)]
    assert [c['failed'] for c in report['calls']] == [True, False]
