"""Ordering of OTLP span events that share a timestamp in backend.advisor.otel.

A span that starts at the exact nanosecond another ends must be placed after that end, so the
advisor's model-turn accounting (ToolCall.llm_turn) does not count it in the previous turn.
"""
from backend.advisor.model import build_trace
from backend.advisor.otel import spans_to_sessions

S = 1_000_000_000


def _span(sid, start, end, attrs, name='span'):
    return {'traceId': 't1', 'spanId': sid, 'name': name, 'startTimeUnixNano': str(start),
            'endTimeUnixNano': str(end),
            'attributes': [{'key': k, 'value': {'stringValue': v}} for k, v in attrs.items()]}


def _llm(sid, start, end):
    return _span(sid, start, end, {'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'm'}, 'chat m')


def _tool(sid, start, end, query='q'):
    return _span(sid, start, end, {'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': 'search',
                                   'gen_ai.tool.call.arguments': '{"q": "%s"}' % query}, 'execute_tool search')


def _session(spans):
    [session] = spans_to_sessions({'resourceSpans': [{'scopeSpans': [{'spans': spans}]}]})
    return session


def _order(session):
    return [(e['kind'], e['call_id']) for e in session['events']]


def test_span_starting_when_another_ends_sorts_after_that_end():
    session = _session([_llm('a', 0, 5 * S), _tool('b', 5 * S, 6 * S), _llm('c', 6 * S, 7 * S)])
    assert _order(session) == [('llm.before', 'a'), ('llm.after', 'a'), ('tool.before', 'b'),
                               ('tool.after', 'b'), ('llm.before', 'c'), ('llm.after', 'c')]
    assert [e['seq'] for e in session['events']] == list(range(1, 7))


def test_tool_starting_at_model_end_counts_in_the_next_turn():
    session = _session([_llm('a', 0, 5 * S), _tool('b', 5 * S, 6 * S), _llm('c', 6 * S, 7 * S)])
    trace = build_trace(session['id'], session['events'])
    assert [c.llm_turn for c in trace.tool_calls] == [1]


def test_parallel_tools_from_one_response_share_a_turn():
    # Two calls issued by the same model response; one starts exactly when the response ends.
    spans = [_llm('a', 0, 5 * S), _tool('b', 5 * S, 6 * S, 'x'), _tool('c', 5 * S + 1000, 6 * S, 'y'),
             _llm('d', 6 * S, 7 * S)]
    session = _session(spans)
    trace = build_trace(session['id'], session['events'])
    assert sorted(c.llm_turn for c in trace.tool_calls) == [1, 1]


def test_zero_length_span_keeps_start_before_end():
    session = _session([_llm('a', 0, 5 * S), _tool('z', 5 * S, 5 * S), _llm('c', 5 * S, 6 * S)])
    order = _order(session)
    assert order.index(('llm.after', 'a')) < order.index(('tool.before', 'z')) < order.index(('tool.after', 'z'))
    trace = build_trace(session['id'], session['events'])
    assert [c.llm_turn for c in trace.tool_calls] == [1]


def test_nested_spans_ending_together_close_inner_first():
    session = _session([_tool('outer', 0, 10 * S, 'o'), _tool('inner', 5 * S, 10 * S, 'i')])
    assert _order(session) == [('tool.before', 'outer'), ('tool.before', 'inner'),
                               ('tool.after', 'inner'), ('tool.after', 'outer')]


def test_spans_opening_together_open_longer_first():
    session = _session([_tool('short', 0, 2 * S, 's'), _tool('long', 0, 9 * S, 'l')])
    assert _order(session) == [('tool.before', 'long'), ('tool.before', 'short'),
                               ('tool.after', 'short'), ('tool.after', 'long')]
