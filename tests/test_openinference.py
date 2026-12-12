"""OpenInference spans (Arize Phoenix instrumentors) import like OTLP GenAI spans, metadata only."""
import pytest
from fastapi.testclient import TestClient

from backend.advisor.model import build_trace
from backend.advisor.otel import spans_to_sessions
from backend.main import app
from backend.otlp import OPENINFERENCE_KINDS, parse_otlp

TRACE = 'b' * 32
TOKEN = {'X-Tracer-Token': 'test-only'}


def attr(key, value):
    if isinstance(value, bool):
        return {'key': key, 'value': {'boolValue': value}}
    if isinstance(value, int):
        return {'key': key, 'value': {'intValue': str(value)}}
    if isinstance(value, float):
        return {'key': key, 'value': {'doubleValue': value}}
    return {'key': key, 'value': {'stringValue': value}}


def span(i, kind, start, end=None, parent=None, error=False, **attrs):
    item = {'traceId': TRACE, 'spanId': f'{i:016x}', 'name': 'ChatOpenAI raw user text',
            'startTimeUnixNano': str(start * 10**9),
            'attributes': [attr('openinference.span.kind', kind)] + [attr(k.replace('__', '.'), v) for k, v in attrs.items()]}
    if end is not None:
        item['endTimeUnixNano'] = str(end * 10**9)
    if parent:
        item['parentSpanId'] = f'{parent:016x}'
    if error:
        item['status'] = {'code': 'STATUS_CODE_ERROR', 'message': 'secret failure text'}
    return item


def batch(*spans):
    return {'resourceSpans': [{'scopeSpans': [{'spans': list(spans)}]}]}


def langgraph_like():
    """AGENT -> CHAIN (structural) -> LLM + TOOL, as LangChain/LangGraph instrumentors emit."""
    return batch(
        span(1, 'AGENT', 1, 10, **{'agent.name': 'planner'}),
        span(2, 'CHAIN', 2, 9, 1),
        span(3, 'LLM', 3, 4, 2, **{'llm.model_name': 'gpt-4o', 'llm.token_count.prompt': 1200,
                                    'llm.token_count.completion': 80, 'llm.token_count.total': 1280,
                                    'llm.token_count.prompt_details.cache_read': 1000,
                                    'llm.token_count.completion_details.reasoning': 16,
                                    'llm.input_messages.0.message.content': 'secret prompt',
                                    'input.value': 'secret input'}),
        span(4, 'TOOL', 5, 8, 2, error=True, **{'tool.name': 'search_docs', 'input.value': '{"q": "secret"}',
                                                 'output.value': 'secret output'}),
        span(5, 'RETRIEVER', 6, 7, 4),
    )


def test_openinference_spans_map_to_calls_and_collapse_chains():
    (events,) = parse_otlp(langgraph_like())
    assert [(e['kind'], e['name']) for e in events] == [
        ('agent.before', 'planner'), ('llm.before', 'gpt-4o'), ('llm.after', 'gpt-4o'),
        ('tool.before', 'search_docs'), ('tool.before', 'retriever'), ('tool.after', 'retriever'),
        ('tool.error', 'search_docs'), ('agent.after', 'planner')]
    by_name = {e['name']: e for e in events if e['kind'].endswith(('.before',))}
    agent_id = '0000000000000001'
    assert by_name['gpt-4o']['parent_call_id'] == agent_id, 'CHAIN spans collapse into their parent'
    assert by_name['search_docs']['parent_call_id'] == agent_id
    assert by_name['retriever']['parent_call_id'] == '0000000000000004'
    assert by_name['retriever']['payload']['span_kind'] == 'retriever'
    assert all(e['payload']['source'] == 'openinference' for e in events)


def test_openinference_usage_lands_on_completion_only():
    (events,) = parse_otlp(langgraph_like())
    before = next(e for e in events if e['kind'] == 'llm.before')
    after = next(e for e in events if e['kind'] == 'llm.after')
    assert 'usage' not in before['payload']
    assert after['payload']['usage'] == {'input_tokens': 1200, 'output_tokens': 80, 'total_tokens': 1280,
                                         'cached_tokens': 1000, 'cache_read_input_tokens': 1000, 'reasoning_tokens': 16}


def test_openinference_content_and_span_names_are_never_imported():
    text = str(parse_otlp(langgraph_like()))
    assert 'secret' not in text and 'raw user text' not in text


def test_gen_ai_usage_is_read_too():
    item = {'traceId': TRACE, 'spanId': '1' * 16, 'startTimeUnixNano': '1000', 'endTimeUnixNano': '2000',
            'attributes': [attr('gen_ai.operation.name', 'chat'), attr('gen_ai.response.model', 'claude-x'),
                           attr('gen_ai.usage.input_tokens', 10), attr('gen_ai.usage.output_tokens', 3),
                           attr('gen_ai.usage.cache_read.input_tokens', 4)]}
    (events,) = parse_otlp(batch(item))
    assert events[0]['name'] == 'claude-x', 'response model is used when no request model is set'
    assert events[1]['payload']['usage'] == {'input_tokens': 10, 'output_tokens': 3, 'cached_tokens': 4,
                                             'cache_read_input_tokens': 4}
    assert events[1]['payload']['source'] == 'otlp-genai'


@pytest.mark.parametrize('value', [{'intValue': '-1'}, {'intValue': 'abc'}, {'doubleValue': 1.5},
                                   {'intValue': str(10**13)}, {'stringValue': '12'}, {'boolValue': True}])
def test_invalid_token_counts_are_dropped(value):
    item = span(1, 'LLM', 1, 2, **{'llm.model_name': 'm'})
    item['attributes'].append({'key': 'llm.token_count.prompt', 'value': value})
    (events,) = parse_otlp(batch(item))
    assert 'usage' not in events[1]['payload']


def test_float_whole_number_counts_are_accepted():
    (events,) = parse_otlp(batch(span(1, 'LLM', 1, 2, **{'llm.token_count.completion': 7.0})))
    assert events[1]['payload']['usage'] == {'output_tokens': 7}
    assert events[0]['name'] == 'llm', 'no model name: fall back to the span kind, not span.name'


def test_lowercase_kind_and_unknown_kinds():
    (events,) = parse_otlp(batch(span(1, 'tool', 1, 2, **{'tool.name': 'x'}), span(2, 'UNKNOWN', 1, 2)))
    assert [(e['kind'], e['name']) for e in events] == [('tool.before', 'x'), ('tool.after', 'x')]
    with pytest.raises(ValueError, match='OpenInference'):
        parse_otlp(batch(span(1, 'CHAIN', 1, 2), span(2, 'PROMPT', 1, 2)))


def test_gen_ai_wins_when_a_span_carries_both_conventions():
    item = span(1, 'TOOL', 1, 2, **{'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'gpt'})
    (events,) = parse_otlp(batch(item))
    assert events[0]['kind'] == 'llm.before' and events[0]['payload']['source'] == 'otlp-genai'


def test_every_openinference_kind_is_covered():
    assert set(OPENINFERENCE_KINDS) == {'LLM', 'EMBEDDING', 'TOOL', 'RETRIEVER', 'RERANKER', 'GUARDRAIL', 'EVALUATOR', 'AGENT'}


def test_api_imports_openinference(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-only')
    client = TestClient(app)
    res = client.post('/api/external/otlp', json=langgraph_like(), headers=TOKEN)
    assert res.status_code == 200, res.text
    session = client.get('/api/sessions/' + res.json()['sessions'][0]['id']).json()
    assert session['status'] == 'completed'
    assert any(e['kind'] == 'tool.error' for e in session['events'])


def test_advisor_reads_openinference_exports():
    (session,) = spans_to_sessions(langgraph_like())
    trace = build_trace(session['id'], session['events'])
    (llm,) = trace.llm_calls
    assert (llm.name, llm.input_tokens, llm.output_tokens, llm.cached_tokens) == ('gpt-4o', 1200, 80, 1000)
    (tool,) = trace.tool_calls
    assert tool.name == 'search_docs' and tool.arguments == {'q': 'secret'} and not tool.ok
    assert tool.result == 'secret output'


def test_advisor_session_id_groups_openinference_traces():
    a = span(1, 'LLM', 1, 2, **{'llm.model_name': 'm', 'session.id': 'chat-42'})
    b = dict(span(2, 'LLM', 3, 4, **{'llm.model_name': 'm', 'session.id': 'chat-42'}), traceId='c' * 32)
    sessions = spans_to_sessions(batch(a, b))
    assert [s['id'] for s in sessions] == ['chat-42'] and len(sessions[0]['events']) == 4


def test_imported_usage_reaches_the_advisor():
    from backend.tracer import Tracer
    (session,) = Tracer().import_timelines(parse_otlp(langgraph_like()))
    (llm,) = build_trace(session.id, session.events).llm_calls
    assert (llm.input_tokens, llm.output_tokens, llm.cached_tokens) == (1200, 80, 1000)
