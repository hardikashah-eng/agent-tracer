"""Reasoning tokens survive the OTLP round trip (export, then POST /api/external/otlp's parser).

No FastAPI needed: calls the exporter and parser directly.
"""
import json

from backend import otlp_export
from backend.otlp import parse_otlp


def _llm_session(usage):
    def ev(seq, kind, payload=None):
        return {'seq': seq, 'ts': 1_700_000_000 + seq, 'kind': kind, 'name': 'model-a', 'call_id': 'c1',
                'parent_call_id': None, 'payload': payload or {}}
    return {'id': 'run-r', 'status': 'ok', 'metadata': {}, 'events': [
        ev(1, 'llm.before', {'messages': []}),
        ev(2, 'llm.after', {'response': 'ok', 'usage': usage}),
    ]}


def _usage_after_import(doc):
    [timeline] = parse_otlp(json.loads(json.dumps(doc)))
    return next(e for e in timeline if e['kind'] == 'llm.after')['payload']['usage']


def _genai_span(attributes):
    attrs = [{'key': 'gen_ai.operation.name', 'value': {'stringValue': 'chat'}},
             {'key': 'gen_ai.request.model', 'value': {'stringValue': 'model-a'}}] + attributes
    return {'resourceSpans': [{'scopeSpans': [{'spans': [{
        'traceId': '1' * 32, 'spanId': '2' * 16, 'name': 'chat model-a',
        'startTimeUnixNano': '1700000000000000000', 'endTimeUnixNano': '1700000001000000000',
        'attributes': attrs}]}]}]}


def test_exported_reasoning_tokens_load_back():
    doc = otlp_export.session_to_otlp(_llm_session(
        {'input_tokens': 50, 'output_tokens': 40, 'output_tokens_details': {'reasoning_tokens': 25}}))
    usage = _usage_after_import(doc)
    assert usage['output_tokens'] == 40
    assert usage['reasoning_tokens'] == 25


def test_genai_reasoning_attribute_is_read():
    doc = _genai_span([{'key': 'gen_ai.usage.output_tokens', 'value': {'intValue': '40'}},
                       {'key': 'gen_ai.usage.reasoning.output_tokens', 'value': {'intValue': '12'}}])
    assert _usage_after_import(doc)['reasoning_tokens'] == 12


def test_genai_name_wins_over_openinference_name_when_both_are_set():
    doc = _genai_span([{'key': 'gen_ai.usage.reasoning.output_tokens', 'value': {'intValue': '12'}},
                       {'key': 'llm.token_count.completion_details.reasoning', 'value': {'intValue': '99'}}])
    assert _usage_after_import(doc)['reasoning_tokens'] == 12


def test_invalid_genai_reasoning_falls_back_to_openinference_and_never_invents_a_count():
    doc = _genai_span([{'key': 'gen_ai.usage.reasoning.output_tokens', 'value': {'intValue': '-3'}},
                       {'key': 'llm.token_count.completion_details.reasoning', 'value': {'intValue': '7'}}])
    assert _usage_after_import(doc)['reasoning_tokens'] == 7
    doc = _genai_span([{'key': 'gen_ai.usage.output_tokens', 'value': {'intValue': '40'}}])
    assert 'reasoning_tokens' not in _usage_after_import(doc)
