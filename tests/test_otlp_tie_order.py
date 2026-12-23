"""OTLP import: steps that share a timestamp come out in the order they happened.

Many exporters round to milliseconds, so a tool often starts on the very timestamp its model call
ended, and a parent often starts or ends on the same timestamp as its child.
"""
from backend.advisor.model import build_trace
from backend.otlp import parse_otlp
from backend.overview import summarize_session

TRACE = 'b' * 32
BASE_MS = 1_700_000_000_000
NAME_KEY = {'invoke_agent': 'gen_ai.agent.name', 'chat': 'gen_ai.request.model', 'execute_tool': 'gen_ai.tool.name'}


def span(i, operation, name, start_ms, end_ms, parent=None, error=False):
    item = {'traceId': TRACE, 'spanId': f'{i:016x}',
            'startTimeUnixNano': str((BASE_MS + start_ms) * 10**6),
            'endTimeUnixNano': str((BASE_MS + end_ms) * 10**6),
            'attributes': [{'key': 'gen_ai.operation.name', 'value': {'stringValue': operation}},
                           {'key': NAME_KEY[operation], 'value': {'stringValue': name}}]}
    if parent:
        item['parentSpanId'] = f'{parent:016x}'
    if error:
        item['status'] = {'code': 2}
    return item


def steps(*spans):
    [events] = parse_otlp({'resourceSpans': [{'scopeSpans': [{'spans': list(spans)}]}]})
    assert [e['seq'] for e in events] == list(range(1, len(events) + 1))
    return events, [(e['kind'], e['name']) for e in events]


# An SDK exports spans as they end, so children come before their parent in the batch.
AGENT_RUN = (span(2, 'chat', 'gpt-4o', 0, 1000, parent=1),
             span(3, 'execute_tool', 'search', 1000, 1500, parent=1),
             span(4, 'chat', 'gpt-4o', 1500, 3000, parent=1),
             span(1, 'invoke_agent', 'planner', 0, 3000))


def test_back_to_back_and_nested_steps_keep_their_order():
    _, order = steps(*AGENT_RUN)
    assert order == [('agent.before', 'planner'), ('llm.before', 'gpt-4o'), ('llm.after', 'gpt-4o'),
                     ('tool.before', 'search'), ('tool.after', 'search'), ('llm.before', 'gpt-4o'),
                     ('llm.after', 'gpt-4o'), ('agent.after', 'planner')]


def test_order_does_not_depend_on_batch_order():
    _, exported = steps(*AGENT_RUN)
    _, reversed_batch = steps(*reversed(AGENT_RUN))
    assert reversed_batch == exported


def test_advisor_counts_a_tool_in_the_turn_that_asked_for_it():
    events, _ = steps(*AGENT_RUN)
    trace = build_trace('s', events)
    assert [(c.name, c.llm_turn) for c in trace.tool_calls] == [('search', 1)]


def test_first_error_is_the_step_that_failed_first():
    # The tool fails and the agent fails with it on the same millisecond; the batch lists the agent first.
    events, order = steps(span(1, 'invoke_agent', 'planner', 0, 2000, error=True),
                          span(2, 'execute_tool', 'search', 1000, 2000, parent=1, error=True))
    assert order[-2:] == [('tool.error', 'search'), ('agent.error', 'planner')]
    row = summarize_session({'id': 's', 'status': 'failed', 'events': events})
    assert row['first_error']['name'] == 'search'


def test_zero_duration_spans_open_before_they_close():
    _, order = steps(span(2, 'execute_tool', 'cache', 500, 500, parent=1),
                     span(1, 'invoke_agent', 'planner', 500, 500),
                     span(3, 'chat', 'gpt-4o', 0, 500))
    assert order == [('llm.before', 'gpt-4o'), ('llm.after', 'gpt-4o'), ('agent.before', 'planner'),
                     ('tool.before', 'cache'), ('tool.after', 'cache'), ('agent.after', 'planner')]


def test_parent_ending_as_a_child_starts_closes_after_the_child():
    _, order = steps(span(2, 'execute_tool', 'flush', 1000, 1000, parent=1),
                     span(1, 'invoke_agent', 'planner', 0, 1000))
    assert order == [('agent.before', 'planner'), ('tool.before', 'flush'), ('tool.after', 'flush'),
                     ('agent.after', 'planner')]


def test_distinct_timestamps_still_decide():
    _, order = steps(span(2, 'execute_tool', 'late', 2000, 2500, parent=1),
                     span(3, 'execute_tool', 'early', 100, 400, parent=1),
                     span(1, 'invoke_agent', 'planner', 0, 3000))
    assert order == [('agent.before', 'planner'), ('tool.before', 'early'), ('tool.after', 'early'),
                     ('tool.before', 'late'), ('tool.after', 'late'), ('agent.after', 'planner')]
