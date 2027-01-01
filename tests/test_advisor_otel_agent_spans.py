"""Agent spans that carry aggregate gen_ai.usage.* must not be read as extra model turns."""
from backend.advisor import analyze_sessions
from backend.advisor.otel import spans_to_sessions

TRACE = '0af7651916cd43dd8448eb211c80319c'


def _span(span_id, start_s, end_s, attrs, parent=None, name='span'):
    span = {'traceId': TRACE, 'spanId': span_id, 'name': name,
            'startTimeUnixNano': str(int(start_s * 1e9)), 'endTimeUnixNano': str(int(end_s * 1e9)),
            'attributes': [{'key': k, 'value': {'intValue': str(v)} if isinstance(v, int) else {'stringValue': v}}
                           for k, v in attrs.items()]}
    if parent:
        span['parentSpanId'] = parent
    return span


def _export(agent_op='invoke_agent'):
    agent = _span('a000000000000001', 100, 110, {
        'gen_ai.operation.name': agent_op, 'gen_ai.agent.name': 'helper',
        # GenAI agent semconv: usage on an agent span is the total of its model calls.
        'gen_ai.usage.input_tokens': 1000, 'gen_ai.usage.output_tokens': 200}, name=f'{agent_op} helper')
    chat1 = _span('c000000000000001', 101, 103, {
        'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'm',
        'gen_ai.usage.input_tokens': 400, 'gen_ai.usage.output_tokens': 120}, parent='a000000000000001', name='chat m')
    tool = _span('t000000000000001', 103, 104, {
        'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': 'search'}, parent='a000000000000001',
        name='execute_tool search')
    chat2 = _span('c000000000000002', 104, 106, {
        'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'm',
        'gen_ai.usage.input_tokens': 600, 'gen_ai.usage.output_tokens': 80}, parent='a000000000000001', name='chat m')
    return {'resourceSpans': [{'scopeSpans': [{'spans': [agent, chat1, tool, chat2]}]}]}


def _llm_after(sessions):
    return [e for s in sessions for e in s['events'] if e['kind'] == 'llm.after']


def test_invoke_agent_span_is_not_a_model_turn():
    sessions = spans_to_sessions(_export())
    llm = _llm_after(sessions)
    assert len(llm) == 2
    assert sum(e['payload']['usage']['input_tokens'] for e in llm) == 1000
    assert {e['call_id'] for e in llm} == {'c000000000000001', 'c000000000000002'}


def test_create_agent_span_is_skipped_too():
    llm = _llm_after(spans_to_sessions(_export('create_agent')))
    assert len(llm) == 2


def test_advisor_report_counts_each_model_call_once():
    report = analyze_sessions(spans_to_sessions(_export()))
    summary = report['summary']
    assert summary['llm_turns'] == 2
    assert summary['total_input_tokens'] == 1000
    assert summary['total_output_tokens'] == 200
    assert summary['tool_calls'] == 1


def test_tool_and_chat_spans_still_read():
    sessions = spans_to_sessions(_export())
    kinds = [e['kind'] for e in sessions[0]['events']]
    assert kinds.count('tool.before') == 1 and kinds.count('llm.before') == 2
