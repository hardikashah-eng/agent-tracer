import io
import json
import os
import sqlite3

import pytest

from backend import trace_mcp
from backend.storage import SQLiteStore
from backend.tracer import Session


def ev(seq, kind, name, payload=None, ts=None, call_id=None):
    e = {'seq': seq, 'ts': ts if ts is not None else 1000.0 + seq, 'kind': kind, 'name': name,
         'call_id': call_id, 'parent_call_id': None, 'payload': payload or {}}
    if kind.endswith('.error'):
        e['error'] = {'type': 'unspecified', 'message': str((payload or {}).get('error')), 'retryable': None}
    return e


def failing_events(offset=0.0):
    return [
        ev(1, 'agent.start', 'agent', {'goal': {'id': 'g1', 'text': 'Fix login tests'}}, ts=offset + 1),
        ev(2, 'llm.before', 'model-a', ts=offset + 2),
        ev(3, 'llm.after', 'model-a', {'response': 'call search'}, ts=offset + 3),
        ev(4, 'tool.before', 'search', {'arguments': {'q': 'login'}}, ts=offset + 4),
        ev(5, 'tool.error', 'search', {'error': 'upstream timeout after 30s', 'error_type': 'timeout'}, ts=offset + 5),
        ev(6, 'tool.before', 'search', {'arguments': {'q': 'login'}}, ts=offset + 6),
        ev(7, 'tool.after', 'search', {'result': 'x' * 5000}, ts=offset + 7),
        ev(8, 'agent.failed', 'agent', {'error': 'gave up'}, ts=offset + 8),
    ]


def passing_events():
    events = failing_events(offset=-500)[:4]
    return events + [ev(5, 'tool.after', 'search', {'result': 'found it'}, ts=-495),
                     ev(6, 'agent.completed', 'agent', ts=-494)]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    store.save_many([
        Session(id='aaa-fail', status='failed', events=failing_events(), seq=8, metadata={'branch': 'fix-login'}),
        Session(id='bbb-pass', status='completed', events=passing_events(), seq=6, metadata={'branch': 'main'}),
        Session(id='ccc-analysis', status='completed', events=[ev(1, 'analysis.completed', 'x')], seq=1,
                metadata={'analysis': 'paired-trials'}),
    ])
    store.close()
    return str(path)


def call(db, name, **args):
    reply = trace_mcp.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                              'params': {'name': name, 'arguments': args}}, trace_mcp.TraceReader(db))
    result = reply['result']
    text = result['content'][0]['text']
    if result['isError']:
        return text, None
    summary, _, body = text.partition('\n\n')
    return summary, json.loads(body)


def test_protocol_handshake_and_tool_list(db):
    reader = trace_mcp.TraceReader(db)
    init = trace_mcp.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-03-26'}}, reader)
    assert init['result']['protocolVersion'] == '2025-03-26'
    assert init['result']['serverInfo']['name'] == 'agent-tracer'
    assert trace_mcp.handle({'jsonrpc': '2.0', 'method': 'notifications/initialized'}, reader) is None
    names = {t['name'] for t in trace_mcp.handle({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'}, reader)['result']['tools']}
    assert names == set(trace_mcp.HANDLERS)
    assert trace_mcp.handle({'jsonrpc': '2.0', 'id': 3, 'method': 'nope'}, reader)['error']['code'] == -32601
    assert trace_mcp.handle(['not', 'an', 'object'], reader)['error']['code'] == -32600


def test_list_sessions_newest_first_with_filters(db):
    summary, body = call(db, 'list_sessions')
    assert summary.startswith('2 matching sessions')  # analysis sessions are hidden
    assert [s['id'] for s in body['sessions']] == ['aaa-fail', 'bbb-pass']
    first = body['sessions'][0]
    assert first == {**first, 'status': 'failed', 'errors': 2, 'tool_calls': 2, 'llm_calls': 1, 'duration_s': 7.0}
    assert [s['id'] for s in call(db, 'list_sessions', status='completed')[1]['sessions']] == ['bbb-pass']
    assert [s['id'] for s in call(db, 'list_sessions', metadata_contains='FIX-LOGIN')[1]['sessions']] == ['aaa-fail']
    assert len(call(db, 'list_sessions', limit=1)[1]['sessions']) == 1


def test_get_session_overview_and_prefix_lookup(db):
    summary, body = call(db, 'get_session', session_id='aaa')
    assert 'is failed' in summary and 'First error at seq 5 (search): upstream timeout' in summary
    assert body['goal'] == {'id': 'g1', 'text': 'Fix login tests'}
    assert body['tools'] == {'search': 2} and body['models'] == {'model-a': 1}
    assert [e['seq'] for e in body['error_events']] == [5, 8]
    assert call(db, 'get_session', session_id='zzz')[0] == 'No session zzz'
    assert call(db, 'get_session')[0] == 'session_id is required'


def test_get_events_filters_pages_and_truncates(db):
    summary, body = call(db, 'get_events', session_id='aaa-fail', kind='tool.*', limit=2, max_payload_chars=100)
    assert [e['seq'] for e in body['events']] == [4, 5]
    assert body['next_from_seq'] == 6 and 'More from seq 6' in summary
    _, page2 = call(db, 'get_events', session_id='aaa-fail', kind='tool.*', from_seq=6, max_payload_chars=100)
    assert [e['seq'] for e in page2['events']] == [6, 7]
    assert page2['events'][1]['payload'].endswith('more chars]') and len(page2['events'][1]['payload']) < 200
    assert call(db, 'get_events', session_id='aaa-fail', limit='ten')[0] == 'limit must be an integer'


def test_search_and_find_errors(db):
    summary, body = call(db, 'search_events', query='LOGIN')
    assert summary.startswith('5 matching events')
    assert {m['session_id'] for m in body['matches']} == {'aaa-fail', 'bbb-pass'}
    assert 'login' in body['matches'][0]['excerpt'].lower()
    assert call(db, 'search_events', query=' ')[0] == 'query is required'
    summary, body = call(db, 'find_errors')
    assert summary.startswith('2 failed events')
    assert body['errors'][0] == {'session_id': 'aaa-fail', 'seq': 5, 'kind': 'tool.error', 'name': 'search',
                                 'message': 'upstream timeout after 30s',
                                 'preceded_by': {'seq': 4, 'kind': 'tool.before', 'name': 'search'}}
    assert call(db, 'find_errors', session_id='bbb-pass')[1]['errors'] == []


def test_diagnose_and_compare(db):
    summary, body = call(db, 'diagnose_session', session_id='aaa-fail')
    assert body['engine'] == 'local-rules-v1' and body['hypotheses']
    assert 'Top:' in summary
    summary, body = call(db, 'compare_sessions', baseline='bbb-pass', candidate='aaa-fail', max_payload_chars=50)
    assert summary.startswith(f"{body['differences_total']} differing steps")
    assert body['metadata_differences'] == {'branch': ['main', 'fix-login']}
    assert all(len(json.dumps(d['candidate'] or {})) < 400 for d in body['differences'])


def test_database_is_never_written(db):
    before = os.stat(db).st_mtime_ns, open(db, 'rb').read()
    for name in trace_mcp.HANDLERS:
        call(db, name, session_id='aaa-fail', baseline='aaa-fail', candidate='bbb-pass', query='x')
    assert (os.stat(db).st_mtime_ns, open(db, 'rb').read()) == before
    with pytest.raises(sqlite3.OperationalError):
        conn = sqlite3.connect(trace_mcp.Path(db).resolve().as_uri() + '?mode=ro', uri=True)
        conn.execute('DELETE FROM sessions')


def test_missing_database_and_answer_cap(tmp_path, db, monkeypatch):
    assert call(str(tmp_path / 'none.sqlite3'), 'list_sessions')[0].startswith('Trace database not found')
    assert call(None, 'list_sessions')[0].startswith('No trace database')
    monkeypatch.setattr(trace_mcp, 'MAX_TEXT', 300)
    reply = trace_mcp.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call', 'params': {
        'name': 'get_events', 'arguments': {'session_id': 'aaa-fail', 'max_payload_chars': 20000}}}, trace_mcp.TraceReader(db))
    assert reply['result']['content'][0]['text'].endswith('narrow the query or lower limit]')


def test_stdio_loop_and_cli(db, capsys):
    stdin = io.StringIO('\n'.join([
        json.dumps({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}),
        'not json',
        json.dumps({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                    'params': {'name': 'list_sessions', 'arguments': {}}}),
    ]) + '\n')
    out = io.StringIO()
    assert trace_mcp.serve(trace_mcp.TraceReader(db), stdin, out) == 0
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get('id') for r in replies] == [1, None, 2]
    assert replies[1]['error']['code'] == -32700
    assert trace_mcp.main(['--db', db, '--call', 'find_errors']) == 0
    assert capsys.readouterr().out.startswith('2 failed events')
    assert trace_mcp.main(['--db', db, '--call', 'unknown']) == 2


def test_reads_while_the_server_is_writing(tmp_path):
    path = tmp_path / 'live.sqlite3'
    store = SQLiteStore(path)  # keeps the WAL connection open, like a running server
    try:
        store.save(Session(id='live-1', status='running', events=failing_events()[:2], seq=2))
        assert [s['id'] for s in call(str(path), 'list_sessions')[1]['sessions']] == ['live-1']
        store.save(Session(id='live-1', status='running', events=failing_events()[:5], seq=5))
        assert call(str(path), 'get_session', session_id='live-1')[1]['events'] == 5
    finally:
        store.close()
