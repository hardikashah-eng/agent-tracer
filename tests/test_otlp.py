from fastapi.testclient import TestClient

from backend.main import app
from backend.otlp import parse_otlp
from backend.storage import SQLiteStore
from backend.tracer import Tracer


TOKEN = {'X-Tracer-Token': 'test-only'}
TRACE = 'a' * 32


def span(i, operation, start, end=None, parent=None):
    item = {'traceId': TRACE, 'spanId': f'{i:016x}', 'startTimeUnixNano': str(start * 10**9),
            'name': 'raw-name-secret', 'attributes': [
                {'key': 'gen_ai.operation.name', 'value': {'stringValue': operation}},
                {'key': 'gen_ai.tool.name', 'value': {'stringValue': 'lookup'}},
                {'key': 'gen_ai.input.messages', 'value': {'stringValue': 'secret-argument'}},
            ]}
    if end is not None:
        item['endTimeUnixNano'] = str(end * 10**9)
    if parent:
        item['parentSpanId'] = f'{parent:016x}'
    return item


def batch(*spans):
    return {'resourceSpans': [{'scopeSpans': [{'spans': list(spans)}]}]}


def test_api_import_pairs_parallel_same_name_and_preserves_incomplete(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-only')
    c = TestClient(app)
    data = batch(span(1, 'invoke_agent', 1, 7), span(2, 'execute_tool', 2, 6, 1),
                 span(3, 'execute_tool', 3, 5, 1), span(4, 'execute_tool', 4, None, 1))
    assert c.post('/api/external/otlp', json=data).status_code == 401
    res = c.post('/api/external/otlp', json=data, headers=TOKEN)
    assert res.status_code == 200, res.text
    s = c.get('/api/sessions/' + res.json()['sessions'][0]['id']).json()
    events = [e for e in s['events'] if e['kind'].startswith('tool.')]
    assert [(int(e['call_id'], 16), e['kind']) for e in events] == [
        (2, 'tool.before'), (3, 'tool.before'), (4, 'tool.before'),
        (4, 'tool.incomplete'), (3, 'tool.after'), (2, 'tool.after')]
    assert all(e['parent_call_id'] == '0000000000000001' for e in events)
    assert s['status'] == 'interrupted'
    assert 'secret' not in str(s)


def test_malformed_or_oversize_rejected(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-only')
    c = TestClient(app)
    assert c.post('/api/external/otlp', json={'invalid': []}, headers=TOKEN).status_code == 422
    assert c.post('/api/external/otlp', content='x' * (2**21 + 1),
                  headers={**TOKEN, 'Content-Type': 'application/json'}).status_code == 413


def test_import_persists(tmp_path):
    db = SQLiteStore(tmp_path / 'test.db')
    timelines = parse_otlp(batch(span(1, 'execute_tool', 1, 2)))
    session = Tracer(db).import_timelines(timelines)[0]
    recovered = Tracer(db).sessions[session.id]
    assert recovered.restored and recovered.status == 'completed'
    assert recovered.events == session.events
    db.close()
