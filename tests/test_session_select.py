"""A session ID repeated in ?session_id=... must count once in usage and advisor reports."""
import os

os.environ['AGENT_TRACER_DB'] = ':memory:'

import json
from types import SimpleNamespace

import pytest

from backend.advisor import analyze_sessions
from backend.session_select import select_sessions
from backend.usage import sessions_usage


def ev(seq, kind, name, payload=None, call_id=None):
    return {'seq': seq, 'ts': float(seq), 'kind': kind, 'name': name, 'call_id': call_id,
            'parent_call_id': None, 'payload': payload or {}}


def run(sid, metadata=None):
    events = [
        ev(1, 'agent.start', 'agent'),
        ev(2, 'llm.before', 'small-model', call_id='m'),
        ev(3, 'llm.after', 'small-model', {'usage': {'input_tokens': 1000, 'output_tokens': 200}}, call_id='m'),
        ev(4, 'tool.before', 'search', {'arguments': {'q': 'x'}}, call_id='t'),
        ev(5, 'tool.after', 'search', {'result': 'ok'}, call_id='t'),
        ev(6, 'agent.completed', 'agent'),
    ]
    return SimpleNamespace(id=sid, status='completed', events=events, metadata=metadata or {})


def store(*sessions):
    by_id = {s.id: s for s in sessions}

    def lookup(sid):
        if sid not in by_id:
            raise LookupError(sid)
        return by_id[sid]
    return lookup, lambda: list(by_id.values())


def test_repeated_ids_select_each_session_once_in_first_mention_order():
    a, b = run('a'), run('b')
    lookup, everything = store(a, b)
    assert [s.id for s in select_sessions(['b', 'a', 'b', 'a'], lookup, everything)] == ['b', 'a']


def test_no_ids_selects_every_session_except_analysis_results():
    lookup, everything = store(run('a'), run('report', {'analysis': 'paired-trials'}), run('b'))
    assert [s.id for s in select_sessions(None, lookup, everything)] == ['a', 'b']
    assert [s.id for s in select_sessions([], lookup, everything)] == ['a', 'b']


def test_unknown_id_still_raises():
    lookup, everything = store(run('a'))
    with pytest.raises(LookupError):
        select_sessions(['a', 'missing'], lookup, everything)


def test_repeated_id_does_not_double_usage_or_advisor_totals():
    lookup, everything = store(run('a'))
    chosen = select_sessions(['a', 'a'], lookup, everything)
    usage = sessions_usage([{'id': s.id, 'events': s.events} for s in chosen])
    assert usage['totals']['input_tokens'] == 1000
    assert [row['session_id'] for row in usage['sessions']] == ['a']
    report = analyze_sessions([{'id': s.id, 'status': s.status, 'events': s.events, 'metadata': s.metadata}
                               for s in chosen])
    assert report['summary']['sessions'] == 1
    assert report['summary']['total_input_tokens'] == 1000
    search = next(t for t in report['tools'] if t['tool'] == 'search')
    assert search['calls'] == 1 and search['session_share'] == 1.0


def _api_session():
    pytest.importorskip('fastapi')
    pytest.importorskip('httpx')
    from backend.tracer import tracer
    s = tracer.create({'purpose': 'session-select-test'})
    tracer.emit(s, 'llm.before', 'small-model', {'call_id': 'k'})
    tracer.emit(s, 'llm.after', 'small-model', {'call_id': 'k', 'usage': {'input_tokens': 1000, 'output_tokens': 1000}})
    tracer.emit(s, 'tool.before', 'search', {'call_id': 't', 'arguments': {'q': 'x'}})
    tracer.emit(s, 'tool.after', 'search', {'call_id': 't', 'result': 'ok'})
    return tracer, s


def test_usage_api_counts_a_repeated_session_id_once(monkeypatch, tmp_path):
    tracer, s = _api_session()
    from fastapi.testclient import TestClient
    from backend.main import app
    prices = tmp_path / 'prices.json'
    prices.write_text(json.dumps({'models': [{'match': 'small-model', 'input': 1.0, 'output': 2.0}]}))
    monkeypatch.setenv('AGENT_TRACER_PRICES', str(prices))
    try:
        with TestClient(app) as client:
            once = client.get('/api/usage', params=[('session_id', s.id)]).json()
            twice = client.get('/api/usage', params=[('session_id', s.id), ('session_id', s.id)]).json()
        assert twice['totals'] == once['totals']
        assert twice['totals']['inferred_cost_usd'] == pytest.approx(0.003)
        assert [row['session_id'] for row in twice['sessions']] == [s.id]
    finally:
        tracer.sessions.pop(s.id)


def test_advisor_api_counts_a_repeated_session_id_once():
    tracer, s = _api_session()
    from fastapi.testclient import TestClient
    from backend.main import app
    try:
        with TestClient(app) as client:
            twice = client.get('/api/advisor', params=[('session_id', s.id), ('session_id', s.id)])
            assert twice.status_code == 200
            body = twice.json()
            assert body['summary']['sessions'] == 1
            assert [row['session_id'] for row in body['sessions']] == [s.id]
            assert next(t for t in body['tools'] if t['tool'] == 'search')['session_share'] == 1.0
            plans = client.get('/api/advisor/verification', params=[('session_id', s.id), ('session_id', s.id)])
            assert plans.status_code == 200
            assert client.get('/api/advisor', params=[('session_id', s.id), ('session_id', 'missing')]).status_code == 404
    finally:
        tracer.sessions.pop(s.id)
