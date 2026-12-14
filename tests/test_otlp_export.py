import json
import os
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

os.environ['AGENT_TRACER_DB'] = ':memory:'

import pytest
from fastapi.testclient import TestClient

from backend import otlp_export
from backend.advisor.otel import spans_to_sessions
from backend.main import app
from backend.otlp import parse_otlp
from backend.storage import SQLiteStore
from backend.tracer import Session, tracer


def ev(seq, kind, name, payload=None, call_id=None, parent=None):
    e = {'seq': seq, 'ts': 1_700_000_000 + seq, 'kind': kind, 'name': name, 'call_id': call_id,
         'parent_call_id': parent, 'payload': payload or {}}
    if kind.endswith('.error'):
        e['error'] = {'type': (payload or {}).get('error_type', 'unspecified'), 'message': (payload or {}).get('error')}
    return e


SECRET = 'sk-do-not-export'


def session():
    return {'id': 'run-1', 'status': 'failed', 'metadata': {'service': 'my-agent'}, 'events': [
        ev(1, 'agent.start', 'coder', {'goal': {'id': 'g1', 'text': 'Fix login'}}),
        ev(2, 'llm.before', 'model-a', {'messages': [{'role': 'user', 'content': SECRET}], 'step_id': 'plan'},
           call_id='c1'),
        ev(3, 'context.snapshot', 'model-a', {'messages': [SECRET]}),
        ev(4, 'llm.after', 'model-a', {'response': 'use search', 'response_model': 'model-a-2026',
                                       'usage': {'input_tokens': 120, 'output_tokens': 30,
                                                 'prompt_tokens_details': {'cached_tokens': 100}},
                                       'cost_usd': 0.002}, call_id='c1'),
        ev(5, 'tool.before', 'search', {'arguments': {'q': SECRET}, 'parent_call_id': 'c1'}, call_id='t1', parent='c1'),
        ev(6, 'tool.error', 'search', {'error': 'upstream timeout', 'error_type': 'timeout'}, call_id='t1'),
        ev(7, 'tool.before', 'run_tests', call_id='t2'),
        ev(8, 'agent.failed', 'coder', {'error': 'gave up'}),
    ]}


def spans_of(doc):
    return [s for r in doc['resourceSpans'] for sc in r['scopeSpans'] for s in sc['spans']]


def attrs(span):
    out = {}
    for a in span['attributes']:
        v = a['value']
        out[a['key']] = (int(v['intValue']) if 'intValue' in v else v.get('stringValue', v.get('boolValue', v.get('doubleValue'))))
    return out


def test_spans_follow_genai_conventions():
    doc = otlp_export.session_to_otlp(session())
    root, chat, search, tests = spans_of(doc)
    assert {a['key']: a['value'] for a in doc['resourceSpans'][0]['resource']['attributes']}['service.name'] == {'stringValue': 'my-agent'}
    assert root['name'] == 'invoke_agent coder' and 'parentSpanId' not in root
    assert root['status']['code'] == otlp_export.STATUS_ERROR
    assert attrs(root)['gen_ai.conversation.id'] == 'run-1'
    assert chat['name'] == 'chat model-a' and chat['parentSpanId'] == root['spanId']
    a = attrs(chat)
    assert a == {**a, 'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'model-a',
                 'gen_ai.response.model': 'model-a-2026', 'gen_ai.usage.input_tokens': 120,
                 'gen_ai.usage.output_tokens': 30, 'gen_ai.usage.cache_read.input_tokens': 100,
                 'agent_tracer.cost_usd': 0.002, 'agent_tracer.step_id': 'plan'}
    assert search['parentSpanId'] == chat['spanId']  # nested through parent_call_id
    assert search['status'] == {'code': 2}
    assert 'upstream timeout' not in json.dumps(doc)
    assert attrs(search)['error.type'] == 'timeout' and attrs(search)['gen_ai.tool.name'] == 'search'
    assert 'endTimeUnixNano' not in tests and attrs(tests)['agent_tracer.incomplete'] is True
    assert int(chat['endTimeUnixNano']) - int(chat['startTimeUnixNano']) == 2_000_000_000
    # Non-call events are metadata-only span events on the call that was open at the time.
    assert [e['name'] for e in chat['events']] == ['context.snapshot']
    assert [e['name'] for e in root['events']] == ['agent.start', 'agent.failed']
    assert len({s['traceId'] for s in spans_of(doc)}) == 1
    assert doc == otlp_export.session_to_otlp(session())  # deterministic IDs


def test_content_is_excluded_unless_asked():
    assert SECRET not in json.dumps(otlp_export.session_to_otlp(session()))
    doc = otlp_export.session_to_otlp(session(), include_content=True, max_content_chars=20)
    chat, search = spans_of(doc)[1:3]
    assert attrs(chat)['gen_ai.input.messages'] == '[{"role": "user", "c... [29 more chars]'
    full = spans_of(otlp_export.session_to_otlp(session(), include_content=True))
    assert SECRET in attrs(full[1])['gen_ai.input.messages'] and attrs(full[1])['gen_ai.output.messages'] == 'use search'
    assert attrs(full[0])['agent_tracer.goal'] == '{"id": "g1", "text": "Fix login"}'
    assert full[2]['status'] == {'code': 2, 'message': 'upstream timeout'}
    assert attrs(search)['gen_ai.tool.call.arguments'].startswith('{"q": "sk-do-not-ex')
    assert attrs(search)['gen_ai.tool.call.arguments'].endswith('more chars]')
    assert 'gen_ai.tool.call.result' not in attrs(search)


def test_round_trip_through_both_importers():
    doc = otlp_export.session_to_otlp(session())
    [timeline] = parse_otlp(json.loads(json.dumps(doc)))
    kinds = [(e['kind'], e['name']) for e in timeline]
    assert kinds == [('agent.before', 'coder'), ('llm.before', 'model-a'), ('llm.after', 'model-a'),
                     ('tool.before', 'search'), ('tool.error', 'search'), ('tool.before', 'run_tests'),
                     ('tool.incomplete', 'run_tests'), ('agent.error', 'coder')]
    by_kind = {e['kind']: e for e in timeline}
    assert by_kind['tool.error']['parent_call_id'] == by_kind['llm.after']['call_id']
    assert by_kind['llm.before']['payload']['step_id'] == 'plan'
    [advisor_session] = spans_to_sessions(doc)
    llm_after = next(e for e in advisor_session['events'] if e['kind'] == 'llm.after')
    assert llm_after['payload']['usage'] == {'input_tokens': 120, 'output_tokens': 30, 'cache_read_input_tokens': 100}


def test_unmatched_and_empty_sessions_still_export():
    doc = otlp_export.session_to_otlp({'id': 'x', 'events': [ev(1, 'tool.after', 'orphan', {'result': 1})]})
    assert [s['name'] for s in spans_of(doc)] == ['invoke_agent agent', 'execute_tool orphan']
    empty = otlp_export.session_to_otlp({'id': 'empty', 'events': [], 'recorded_at': 1_700_000_000.0})
    assert spans_of(empty)[0]['startTimeUnixNano'] == str(1_700_000_000 * 10**9)
    assert len(otlp_export.sessions_to_otlp([session(), {'id': 'y', 'events': []}])['resourceSpans']) == 2


def test_api_download():
    s = tracer.create({'purpose': 'otlp-export'})
    tracer.emit(s, 'llm.before', 'model-a', {'messages': [SECRET]})
    tracer.emit(s, 'llm.error', 'model-a', {'error': 'private synthetic failure', 'error_type': 'timeout'})
    with TestClient(app) as client:
        r = client.get(f'/api/sessions/{s.id}/otlp')
        assert r.status_code == 200 and 'attachment' in r.headers['content-disposition']
        assert SECRET not in r.text and 'private synthetic failure' not in r.text
        assert spans_of(r.json())[1]['status'] == {'code': 2}
        assert attrs(spans_of(r.json())[1])['error.type'] == 'timeout'
        full = client.get(f'/api/sessions/{s.id}/otlp', params={'include_content': 'true'}).text
        assert SECRET in full and 'private synthetic failure' in full
        assert client.get('/api/sessions/nope/otlp').status_code == 404


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    body = session()
    store.save_many([Session(id=body['id'], status=body['status'], events=body['events'], seq=8, metadata=body['metadata']),
                     Session(id='other', status='completed', events=[], seq=0)])
    store.close()
    return str(path)


def test_cli_writes_file_and_rejects_unknown_sessions(db, tmp_path, capsys):
    out = tmp_path / 'run.otlp.json'
    assert otlp_export.main(['--db', db, '--session', 'run-1', '-o', str(out)]) == 0
    assert 'Wrote 1 sessions (4 spans)' in capsys.readouterr().err
    assert len(spans_of(json.loads(out.read_text()))) == 4
    assert otlp_export.main(['--db', db, '--all']) == 0
    assert len(json.loads(capsys.readouterr().out)['resourceSpans']) == 2
    with pytest.raises(SystemExit):
        otlp_export.main(['--db', db, '--session', 'missing'])
    with pytest.raises(SystemExit):
        otlp_export.main(['--db', db])


def test_cli_posts_to_a_local_otlp_receiver(db, capsys):
    received = []

    class Receiver(BaseHTTPRequestHandler):
        def do_POST(self):
            received.append((self.path, dict(self.headers), json.loads(self.rfile.read(int(self.headers['Content-Length'])))))
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = HTTPServer(('127.0.0.1', 0), Receiver)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f'http://127.0.0.1:{server.server_port}/v1/traces'
        assert otlp_export.main(['--db', db, '--session', 'run-1', '--endpoint', url, '--header', 'X-Team=dev']) == 0
    finally:
        server.shutdown()
    path, headers, body = received[0]
    assert path == '/v1/traces' and headers['Content-Type'] == 'application/json' and headers['X-Team'] == 'dev'
    assert len(spans_of(body)) == 4
    assert 'HTTP 200' in capsys.readouterr().err
    assert otlp_export.main(['--db', db, '--all', '--endpoint', 'http://127.0.0.1:9/v1/traces']) == 1
    with pytest.raises(ValueError):
        otlp_export.post({}, 'file:///etc/passwd')
