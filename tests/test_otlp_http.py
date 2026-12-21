"""The OTLP/HTTP receiver's pieces, without FastAPI: protobuf decoding, gzip, merging batches."""
import gzip
import json
import struct

import pytest

from backend import otlp_export
from backend.otlp import MAX_BODY, parse_otlp, parse_otlp_traces
from backend.otlp_proto import (LENGTH, MAX_ITEMS, decode_trace_request, encode_status, encode_trace_response,
                                _encode_field as _field)
from backend.otlp_receiver import (JSON, PROTOBUF, TooLarge, Unsupported, bearer_token, decompress,
                                   error_body, media_format, merge_events, read_batch, success_body)
from backend.storage import SQLiteStore
from backend.tracer import Tracer

from .otlp_pb_schema import PB, encode_request, to_json

needs_protobuf = pytest.mark.skipif(PB is None, reason='protobuf runtime not installed')
TRACE, OTHER = 'c' * 32, 'd' * 32
S = 10**9


def sid(i):
    return f'{i:016x}'


def genai_resources(trace=TRACE, offset=0):
    """An agent that calls a model and a tool, plus an HTTP span the importer should collapse."""
    return [{'attributes': {'service.name': 'coder-agent'}, 'spans': [
        {'trace_id': trace, 'span_id': sid(1), 'start': (1 + offset) * S, 'end': (9 + offset) * S,
         'name': 'invoke_agent secret-name', 'attributes': {'gen_ai.operation.name': 'invoke_agent',
                                                            'gen_ai.agent.name': 'coder'}},
        {'trace_id': trace, 'span_id': sid(2), 'parent': sid(1), 'start': (2 + offset) * S, 'end': (3 + offset) * S,
         'attributes': {'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'model-a',
                        'gen_ai.usage.input_tokens': 120, 'gen_ai.usage.output_tokens': 7,
                        'gen_ai.input.messages': 'secret prompt', 'tags': ['secret', 'list']},
         'events': ['secret event text']},
        {'trace_id': trace, 'span_id': sid(3), 'parent': sid(1), 'start': (4 + offset) * S, 'end': (5 + offset) * S,
         'attributes': {'http.method': 'GET'}},
        {'trace_id': trace, 'span_id': sid(4), 'parent': sid(3), 'start': (4 + offset) * S, 'end': (5 + offset) * S,
         'status': 2, 'attributes': {'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': 'search'}},
    ]}]


def openinference_resources():
    return [{'attributes': {'service.name': 'phoenix-app'}, 'spans': [
        {'trace_id': OTHER, 'span_id': sid(1), 'start': 1 * S, 'end': 6 * S,
         'attributes': {'openinference.span.kind': 'AGENT', 'agent.name': 'planner'}},
        {'trace_id': OTHER, 'span_id': sid(2), 'parent': sid(1), 'start': 2 * S, 'end': 5 * S,
         'attributes': {'openinference.span.kind': 'CHAIN'}},
        {'trace_id': OTHER, 'span_id': sid(3), 'parent': sid(2), 'start': 3 * S, 'end': 4 * S,
         'attributes': {'openinference.span.kind': 'LLM', 'llm.model_name': 'gpt-x',
                        'llm.token_count.prompt': 50, 'llm.token_count.completion': 5,
                        'input.value': 'secret input'}},
    ]}]


def kinds(events):
    return [(e['kind'], e['name']) for e in events]


# --- protobuf decoding ---------------------------------------------------------------------------

def test_golden_bytes_decode_without_protobuf_runtime():
    """A hand-assembled request: one span with IDs, start and end, a string attribute and an error."""
    def field(number, wire, payload):
        key = bytes([number << 3 | wire])
        return key + (bytes([len(payload)]) + payload if wire == 2 else payload)
    kv = field(1, 2, b'gen_ai.operation.name') + field(2, 2, field(1, 2, b'chat'))
    span = (field(1, 2, bytes.fromhex(TRACE)) + field(2, 2, bytes.fromhex(sid(7))) + field(5, 2, b'secret name')
            + field(7, 1, struct.pack('<Q', 2 * S)) + field(8, 1, struct.pack('<Q', 3 * S))
            + field(9, 2, kv) + field(15, 2, field(3, 0, b'\x02')))
    request = field(1, 2, field(2, 2, field(2, 2, span)))
    doc = decode_trace_request(request)
    (spans,) = [s['spans'] for rs in doc['resourceSpans'] for s in rs['scopeSpans']]
    assert spans == [{'traceId': TRACE, 'spanId': sid(7), 'startTimeUnixNano': str(2 * S),
                      'endTimeUnixNano': str(3 * S), 'status': {'code': 2},
                      'attributes': [{'key': 'gen_ai.operation.name', 'value': {'stringValue': 'chat'}}]}]
    (events,) = parse_otlp(doc)
    assert kinds(events) == [('llm.before', 'chat'), ('llm.error', 'chat')]


@needs_protobuf
@pytest.mark.parametrize('resources', [genai_resources(), openinference_resources()], ids=['genai', 'openinference'])
def test_protobuf_and_json_give_the_same_timeline(resources):
    from_pb = parse_otlp_traces(decode_trace_request(encode_request(resources)))
    from_json = parse_otlp_traces(json.loads(json.dumps(to_json(resources))))
    assert from_pb == from_json
    (trace,), skipped = from_pb
    assert skipped == 0 and trace['service'] in ('coder-agent', 'phoenix-app')


@needs_protobuf
def test_protobuf_genai_contract():
    (trace,), _ = read_batch(encode_request(genai_resources()), PROTOBUF)
    events = trace['events']
    assert trace['trace_id'] == TRACE
    assert kinds(events) == [('agent.before', 'coder'), ('llm.before', 'model-a'), ('llm.after', 'model-a'),
                             ('tool.before', 'search'), ('tool.error', 'search'), ('agent.after', 'coder')]
    tool = events[3]
    assert tool['parent_call_id'] == sid(1)  # the HTTP span between them is collapsed
    assert events[2]['payload']['usage'] == {'input_tokens': 120, 'output_tokens': 7}
    text = json.dumps(events)
    assert 'secret' not in text and 'GET' not in text


@needs_protobuf
def test_protobuf_skips_names_events_lists_and_bytes():
    resources = genai_resources()
    resources[0]['spans'][1]['attributes']['blob'] = b'secret-bytes'
    doc = json.dumps(decode_trace_request(encode_request(resources)))
    for text in ('secret-name', 'secret event text', 'secret-bytes', '"list"'):
        assert text not in doc  # string attributes stay in memory for the importer, which drops them
    doc = json.loads(doc)
    llm = doc['resourceSpans'][0]['scopeSpans'][0]['spans'][1]
    assert {'key': 'tags', 'value': {}} in llm['attributes'] and 'name' not in llm and 'events' not in llm


@needs_protobuf
def test_negative_and_large_integers_round_trip():
    resources = [{'spans': [{'trace_id': TRACE, 'span_id': sid(1), 'start': S, 'end': 2 * S, 'attributes': {
        'gen_ai.operation.name': 'chat', 'gen_ai.usage.input_tokens': -4, 'gen_ai.usage.output_tokens': 2**35}}]}]
    doc = decode_trace_request(encode_request(resources))
    attrs = doc['resourceSpans'][0]['scopeSpans'][0]['spans'][0]['attributes']
    assert {'key': 'gen_ai.usage.input_tokens', 'value': {'intValue': '-4'}} in attrs
    (events,) = parse_otlp(doc)
    assert events[1]['payload']['usage'] == {'output_tokens': 2**35}  # negative counts are dropped


@pytest.mark.parametrize('data', [b'\x0a\x05abc', b'\x0a', b'\x0b\x00', b'\x08' + b'\xff' * 11, b'\x00\x00',
                                  b'\x0a\x03\x12\x01\xff'])
def test_malformed_protobuf_is_a_value_error(data):
    with pytest.raises(ValueError):
        decode_trace_request(data)


def test_wrong_wire_type_for_a_known_field_is_rejected():
    with pytest.raises(ValueError):
        decode_trace_request(b'\x08\x01')  # resource_spans sent as a varint


def test_item_budget_bounds_tiny_attribute_floods():
    span = _field(1, LENGTH, bytes(16)) + _field(9, LENGTH, b'') * (MAX_ITEMS + 1)  # empty KeyValues
    request = _field(1, LENGTH, _field(2, LENGTH, _field(2, LENGTH, span)))
    assert len(request) < MAX_BODY
    with pytest.raises(ValueError, match='Too many'):
        decode_trace_request(request)


def test_unknown_fields_are_skipped():
    unknown = b'\xa0\x06\x01' + b'\xa9\x06' + bytes(8) + b'\xad\x06' + bytes(4)  # fields 100 (varint, 64, 32 bit)
    assert decode_trace_request(unknown) == {'resourceSpans': []}


@needs_protobuf
def test_responses_parse_with_the_protobuf_runtime():
    assert encode_trace_response() == b''
    response = PB['ExportTraceServiceResponse'].FromString(encode_trace_response(3, 'three not stored'))
    assert response.partial_success.rejected_spans == 3
    assert response.partial_success.error_message == 'three not stored'
    status = PB['RpcStatus'].FromString(encode_status(3, 'bad batch'))
    assert (status.code, status.message) == (3, 'bad batch')


# --- HTTP pieces ---------------------------------------------------------------------------------

@pytest.mark.parametrize('header,expected', [
    ('application/json', JSON), ('Application/JSON; charset=utf-8', JSON), ('application/x-protobuf', PROTOBUF),
    ('application/protobuf', PROTOBUF), ('text/plain', None), (None, None), ('', None)])
def test_media_format(header, expected):
    assert media_format(header) == expected


@pytest.mark.parametrize('header,expected', [
    ('Bearer abc', 'abc'), ('bearer  abc ', 'abc'), ('Basic abc', None), ('Bearer', None), (None, None)])
def test_bearer_token(header, expected):
    assert bearer_token(header) == expected


def test_gzip_is_read_and_bounded():
    body = json.dumps(to_json(openinference_resources())).encode()
    assert decompress(gzip.compress(body), 'gzip') == body
    assert decompress(body, None) == body and decompress(body, 'identity') == body
    with pytest.raises(TooLarge):
        decompress(gzip.compress(b' ' * (MAX_BODY + 1)), 'gzip')
    with pytest.raises(ValueError):
        decompress(gzip.compress(body)[:-12], 'gzip')
    with pytest.raises(ValueError):
        decompress(gzip.compress(body) + b'junk', 'gzip')
    with pytest.raises(ValueError):
        decompress(b'not gzip', 'gzip')
    with pytest.raises(Unsupported):
        decompress(body, 'br')


def test_read_batch_counts_traces_with_nothing_to_import():
    doc = to_json(openinference_resources())
    doc['resourceSpans'].append({'scopeSpans': [{'spans': [
        {'traceId': 'e' * 32, 'spanId': sid(1), 'startTimeUnixNano': '1', 'attributes': []},
        {'traceId': 'e' * 32, 'spanId': sid(2), 'startTimeUnixNano': '1', 'attributes': []}]}]})
    traces, skipped = read_batch(json.dumps(doc).encode(), JSON)
    assert [t['trace_id'] for t in traces] == [OTHER] and skipped == 2
    traces, skipped = read_batch(json.dumps({'resourceSpans': []}).encode(), JSON)
    assert traces == [] and skipped == 0
    with pytest.raises(ValueError):
        parse_otlp({'resourceSpans': []})  # the older endpoint still refuses an empty batch


@pytest.mark.parametrize('body', [b'{', b'[]', b'{"resourceSpans": 3}', b'\xff\xfe\x00'])
def test_read_batch_bad_json_is_a_value_error(body):
    with pytest.raises(ValueError):
        read_batch(body, JSON)


def test_deeply_nested_json_is_a_value_error():
    with pytest.raises(ValueError):
        read_batch(b'[' * 100000 + b']' * 100000, JSON)


def test_success_and_error_bodies():
    assert success_body(JSON, 0) == (b'{}', 'application/json')
    content, media = success_body(JSON, 2)
    assert json.loads(content)['partialSuccess']['rejectedSpans'] == 2 and media == 'application/json'
    assert success_body(PROTOBUF, 0) == (b'', 'application/x-protobuf')
    assert json.loads(error_body(JSON, 3, 'bad')[0]) == {'code': 3, 'message': 'bad'}
    assert error_body(None, 12, 'unsupported')[1] == 'application/json'
    assert error_body(PROTOBUF, 3, 'bad') == (encode_status(3, 'bad'), 'application/x-protobuf')


# --- merging batches into one session per trace --------------------------------------------------

def split_batches():
    """The same trace as an SDK's batch processor sends it: children first, the root span later."""
    spans = to_json(genai_resources())['resourceSpans'][0]
    first = {'resourceSpans': [{**spans, 'scopeSpans': [{'spans': spans['scopeSpans'][0]['spans'][1:]}]}]}
    second = {'resourceSpans': [{**spans, 'scopeSpans': [{'spans': spans['scopeSpans'][0]['spans'][:1]}]}]}
    return first, second


def test_batches_of_one_trace_merge_into_one_session(tmp_path):
    store = SQLiteStore(tmp_path / 'traces.db')
    tracer = Tracer(store)
    first, second = split_batches()
    (a,) = tracer.import_traces(read_batch(json.dumps(first).encode(), JSON)[0])
    (b,) = tracer.import_traces(read_batch(json.dumps(second).encode(), JSON)[0])
    assert a is b and len(tracer.sessions) == 1
    whole, _ = read_batch(json.dumps(to_json(genai_resources())).encode(), JSON)
    assert kinds(b.events) == kinds(whole[0]['events'])
    assert [e['seq'] for e in b.events] == list(range(1, len(b.events) + 1)) and b.seq == len(b.events)
    assert b.metadata == {'source': 'otlp-http', 'trace_id': TRACE, 'service_name': 'coder-agent'}
    assert b.status == 'completed' and b.restored
    reloaded = Tracer(store).sessions[b.id]
    assert reloaded.events == b.events and reloaded.metadata == b.metadata
    store.close()


def test_retried_batch_is_not_duplicated_and_other_traces_stay_apart():
    tracer = Tracer()
    body = json.dumps(to_json(genai_resources() + openinference_resources())).encode()
    first = tracer.import_traces(read_batch(body, JSON)[0])
    again = tracer.import_traces(read_batch(body, JSON)[0])
    assert {s.id for s in first} == {s.id for s in again} and len(tracer.sessions) == 2
    by_trace = {s.metadata['trace_id']: s for s in again}
    assert len(by_trace[TRACE].events) == 6 and len(by_trace[OTHER].events) == 4


def test_later_end_replaces_an_incomplete_span():
    open_span = {'resourceSpans': [{'scopeSpans': [{'spans': [{
        'traceId': TRACE, 'spanId': sid(1), 'startTimeUnixNano': str(S),
        'attributes': [{'key': 'gen_ai.operation.name', 'value': {'stringValue': 'execute_tool'}},
                       {'key': 'gen_ai.tool.name', 'value': {'stringValue': 'build'}}]}]}]}]}
    tracer = Tracer()
    (s,) = tracer.import_traces(read_batch(json.dumps(open_span).encode(), JSON)[0])
    assert s.status == 'interrupted'
    open_span['resourceSpans'][0]['scopeSpans'][0]['spans'][0]['endTimeUnixNano'] = str(2 * S)
    (s,) = tracer.import_traces(read_batch(json.dumps(open_span).encode(), JSON)[0])
    assert kinds(s.events) == [('tool.before', 'build'), ('tool.after', 'build')] and s.status == 'completed'


def test_merge_keeps_starts_before_ends_at_equal_times():
    def ev(seq, ts, kind, call):
        return {'seq': seq, 'ts': ts, 'kind': kind, 'name': 'x', 'call_id': call, 'payload': {}}
    old = [ev(1, 2.0, 'tool.after', 'b')]
    merged = merge_events(old, [ev(1, 1.0, 'tool.before', 'b'), ev(2, 2.0, 'tool.before', 'c')])
    assert [(e['kind'], e['call_id'], e['seq']) for e in merged] == [
        ('tool.before', 'b', 1), ('tool.before', 'c', 2), ('tool.after', 'b', 3)]


def test_service_name_is_redacted_like_other_metadata():
    resources = openinference_resources()
    resources[0]['attributes']['service.name'] = 'svc sk-ant-' + 'A' * 24
    (s,) = Tracer(redaction='secrets').import_traces(read_batch(json.dumps(to_json(resources)).encode(), JSON)[0])
    assert 'sk-ant-' not in s.metadata['service_name'] and s.metadata['trace_id'] == OTHER


def test_agent_tracer_export_loads_back_through_the_receiver():
    session = {'id': 'run-1', 'status': 'completed', 'metadata': {'agent': 'coder'}, 'recorded_at': 10.0, 'events': [
        {'seq': 1, 'ts': 1.0, 'kind': 'llm.before', 'name': 'model-a', 'call_id': 'c1', 'payload': {}},
        {'seq': 2, 'ts': 2.0, 'kind': 'llm.after', 'name': 'model-a', 'call_id': 'c1',
         'payload': {'usage': {'input_tokens': 3, 'output_tokens': 1}}},
        {'seq': 3, 'ts': 3.0, 'kind': 'agent.completed', 'name': 'coder', 'payload': {}}]}
    doc = otlp_export.session_to_otlp(session)
    (trace,), skipped = read_batch(json.dumps(doc).encode(), JSON)
    assert skipped == 0 and ('llm.after', 'model-a') in kinds(trace['events'])
