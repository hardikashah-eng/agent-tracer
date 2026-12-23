"""The advisor's per-session timeline must mark failed model calls as failed.

Tool calls already carried their real outcome, but every model call was written with
``ok: True``, so a 429 or an API error drawn in the Harness Advisor waterfall looked like a
successful call (no red bar, no "failed" tooltip) and the JSON report said the same.
"""
from backend.advisor import analyze_sessions
from backend.advisor.model import build_trace
from backend.otlp import parse_otlp


def _event(seq, kind, name, call_id=None, payload=None):
    return {'seq': seq, 'ts': float(seq), 'kind': kind, 'name': name, 'call_id': call_id, 'payload': payload or {}}


def _timeline(events, status='failed'):
    report = analyze_sessions([{'id': 's1', 'status': status, 'events': events}])
    return report['sessions'][0]['timeline']


def test_llm_error_is_not_ok_in_timeline():
    events = [
        _event(1, 'agent.start', 'agent'),
        _event(2, 'llm.before', 'gpt-x', 'm1'),
        _event(3, 'llm.error', 'gpt-x', 'm1', {'error': '429 rate limited', 'error_type': 'RateLimitError'}),
        _event(4, 'llm.before', 'gpt-x', 'm2'),
        _event(5, 'llm.after', 'gpt-x', 'm2', {'usage': {'input_tokens': 10, 'output_tokens': 2}}),
        _event(6, 'agent.completed', 'agent'),
    ]
    llm = [t for t in _timeline(events, 'completed') if t['kind'] == 'llm']
    assert [(t['seq'], t['ok']) for t in llm] == [(2, False), (4, True)]


def test_llm_after_reporting_failure_is_not_ok():
    events = [
        _event(1, 'llm.before', 'claude', 'm1'),
        _event(2, 'llm.after', 'claude', 'm1', {'success': False, 'error': 'overloaded_error'}),
    ]
    trace = build_trace('s1', events)
    assert [c.ok for c in trace.llm_calls] == [False]


def test_tool_and_model_failures_are_reported_alike():
    events = [
        _event(1, 'llm.before', 'gpt-x', 'm1'),
        _event(2, 'llm.after', 'gpt-x', 'm1', {'usage': {'input_tokens': 5, 'output_tokens': 1}}),
        _event(3, 'tool.before', 'search', 't1', {'arguments': {'q': 'a'}}),
        _event(4, 'tool.error', 'search', 't1', {'error': 'timeout'}),
        _event(5, 'llm.before', 'gpt-x', 'm2'),
        _event(6, 'llm.error', 'gpt-x', 'm2', {'error': 'context length exceeded'}),
    ]
    rows = {(t['kind'], t['seq']): t['ok'] for t in _timeline(events)}
    assert rows == {('llm', 1): True, ('tool', 3): False, ('llm', 5): False}


def test_failed_otlp_chat_span_stays_failed_in_advisor_timeline():
    """End to end: a GenAI chat span with an ERROR status imports as llm.error and must stay failed."""
    attrs = [{'key': 'gen_ai.operation.name', 'value': {'stringValue': 'chat'}},
             {'key': 'gen_ai.request.model', 'value': {'stringValue': 'gpt-x'}}]
    span = {'traceId': '1' * 32, 'spanId': '2' * 16, 'name': 'chat gpt-x', 'startTimeUnixNano': '1000000000',
            'endTimeUnixNano': '2000000000', 'attributes': attrs, 'status': {'code': 2, 'message': 'rate limited'}}
    events = parse_otlp({'resourceSpans': [{'scopeSpans': [{'spans': [span]}]}]})[0]
    assert [e['kind'] for e in events] == ['llm.before', 'llm.error']
    assert [t['ok'] for t in _timeline(events)] == [False]


def test_llm_call_ok_defaults_to_true_for_existing_callers():
    from backend.advisor.model import LLMCall
    call = LLMCall(session_id='s', name='m', seq=1, duration_ms=None, input_tokens=None, output_tokens=None,
                   cached_tokens=None, output=None)
    assert call.ok is True
