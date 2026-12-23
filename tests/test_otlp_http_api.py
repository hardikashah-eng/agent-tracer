"""POST /v1/traces: the standard OTLP/HTTP endpoint an OpenTelemetry exporter can point at."""
import gzip
import json

import pytest
from fastapi.testclient import TestClient

from backend.main import app, tracer
from backend.otlp_proto import encode_status

from .otlp_pb_schema import PB, encode_request, to_json
from .test_otlp_http import TRACE, genai_resources, openinference_resources, split_batches

TOKEN = {'X-Tracer-Token': 'test-only'}
JSON_HEADERS = {**TOKEN, 'Content-Type': 'application/json'}
PROTO_HEADERS = {**TOKEN, 'Content-Type': 'application/x-protobuf'}


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-only')
    return TestClient(app)


def sessions_for(trace_id):
    return [s for s in tracer.all()
            if s.metadata.get('source') == 'otlp-http' and s.metadata.get('trace_id') == trace_id]


def test_token_is_required_in_either_header(client):
    body = json.dumps(to_json(openinference_resources()))
    assert client.post('/v1/traces', content=body, headers={'Content-Type': 'application/json'}).status_code == 401
    bad = {'Content-Type': 'application/json', 'Authorization': 'Bearer wrong'}
    assert client.post('/v1/traces', content=body, headers=bad).status_code == 401
    ok = {'Content-Type': 'application/json', 'Authorization': 'Bearer test-only'}
    assert client.post('/v1/traces', content=body, headers=ok).status_code == 200


def test_json_batch_imports_and_answers_like_a_collector(client):
    res = client.post('/v1/traces', content=json.dumps(to_json(openinference_resources())), headers=JSON_HEADERS)
    assert res.status_code == 200 and res.json() == {}
    assert res.headers['content-type'].startswith('application/json')


@pytest.mark.skipif(PB is None, reason='protobuf runtime not installed')
def test_protobuf_gzip_batch_imports(client):
    body = gzip.compress(encode_request(genai_resources(trace='1' * 32)))
    res = client.post('/v1/traces', content=body, headers={**PROTO_HEADERS, 'Content-Encoding': 'gzip'})
    assert res.status_code == 200 and res.content == b''
    assert res.headers['content-type'] == 'application/x-protobuf'
    (s,) = sessions_for('1' * 32)
    detail = client.get(f'/api/sessions/{s.id}').json()
    assert [e['kind'] for e in detail['events']][:2] == ['agent.before', 'llm.before']
    assert 'secret' not in json.dumps(detail)


def test_batches_of_one_trace_open_one_session(client):
    first, second = split_batches()
    for part in (first, second):
        assert client.post('/v1/traces', content=json.dumps(part), headers=JSON_HEADERS).status_code == 200
    (s,) = sessions_for(TRACE)
    assert [e['kind'] for e in s.events] == ['agent.before', 'llm.before', 'llm.after', 'tool.before', 'tool.error',
                                             'agent.after']


def test_trace_with_nothing_to_import_is_a_partial_success(client):
    doc = {'resourceSpans': [{'scopeSpans': [{'spans': [
        {'traceId': '2' * 32, 'spanId': '1' * 16, 'startTimeUnixNano': '1', 'attributes': []}]}]}]}
    res = client.post('/v1/traces', content=json.dumps(doc), headers=JSON_HEADERS)
    assert res.status_code == 200
    assert res.json()['partialSuccess']['rejectedSpans'] == 1
    assert sessions_for('2' * 32) == []


def test_errors_use_otlp_status_codes_and_never_echo_the_batch(client):
    res = client.post('/v1/traces', content=b'{"resourceSpans": [{"secret": 1', headers=JSON_HEADERS)
    assert res.status_code == 400 and 'secret' not in res.text and res.json()['code'] == 3
    res = client.post('/v1/traces', content=b'\x0a\x05abc', headers=PROTO_HEADERS)
    assert res.status_code == 400 and res.content == encode_status(3, 'Invalid or unsupported OTLP trace batch')
    res = client.post('/v1/traces', content=b'{}', headers={**TOKEN, 'Content-Type': 'text/plain'})
    assert res.status_code == 415
    res = client.post('/v1/traces', content=b'{}', headers={**JSON_HEADERS, 'Content-Encoding': 'br'})
    assert res.status_code == 415
    res = client.post('/v1/traces', content=b'x' * (2**21 + 1), headers=JSON_HEADERS)
    assert res.status_code == 413
    res = client.post('/v1/traces', content=gzip.compress(b' ' * (2**21 + 1)),
                      headers={**JSON_HEADERS, 'Content-Encoding': 'gzip'})
    assert res.status_code == 413
