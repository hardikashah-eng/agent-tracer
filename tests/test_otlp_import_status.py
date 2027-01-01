"""An OTLP import keeps a failed agent run failed (no FastAPI needed).

Before this fix Tracer.import_timelines marked every imported trace 'completed' unless a span
was left open, so a run whose top-level agent span carried STATUS_CODE_ERROR (including our own
export of a failed session) came back as completed, and every status consumer (overview filters,
advisor success rates, infrastructure failure rates) counted it as a success.
"""
from backend.advisor.metrics import session_success
from backend.advisor.model import build_trace
from backend.otlp import parse_otlp
from backend.otlp_export import session_to_otlp
from backend.overview import overview
from backend.tracer import Tracer, timeline_status

TRACE = 'b' * 32
ERROR = {'code': 2, 'message': 'agent run failed'}


def span(i, operation, start, end=None, parent=None, status=None, name='lookup'):
    item = {'traceId': TRACE, 'spanId': f'{i:016x}', 'startTimeUnixNano': str(start * 10**9),
            'attributes': [{'key': 'gen_ai.operation.name', 'value': {'stringValue': operation}},
                           {'key': 'gen_ai.tool.name', 'value': {'stringValue': name}},
                           {'key': 'gen_ai.agent.name', 'value': {'stringValue': name}}]}
    if end is not None:
        item['endTimeUnixNano'] = str(end * 10**9)
    if parent:
        item['parentSpanId'] = f'{parent:016x}'
    if status:
        item['status'] = status
    return item


def batch(*spans):
    return {'resourceSpans': [{'scopeSpans': [{'spans': list(spans)}]}]}


def imported(document):
    (session,) = Tracer().import_timelines(parse_otlp(document))
    return session


def test_failed_root_agent_span_imports_as_failed():
    s = imported(batch(span(1, 'invoke_agent', 1, 9, status=ERROR, name='bot'),
                       span(2, 'execute_tool', 2, 3, parent=1)))
    assert s.status == 'failed'


def test_failed_root_with_an_open_child_is_failed_not_interrupted():
    # The run ended, with an error; the child left open is part of that failure.
    s = imported(batch(span(1, 'invoke_agent', 1, 9, status=ERROR, name='bot'),
                       span(2, 'execute_tool', 2, None, parent=1)))
    assert s.status == 'failed'


def test_status_code_string_form_is_read_too():
    s = imported(batch(span(1, 'invoke_agent', 1, 9, status={'code': 'STATUS_CODE_ERROR'}, name='bot')))
    assert s.status == 'failed'


def test_exported_failed_session_round_trips_as_failed():
    body = {'id': 'run-1', 'status': 'failed', 'events': [
        {'seq': 1, 'ts': 100.0, 'kind': 'agent.start', 'name': 'bot', 'payload': {}},
        {'seq': 2, 'ts': 100.1, 'kind': 'tool.before', 'name': 'search', 'call_id': 't1', 'payload': {}},
        {'seq': 3, 'ts': 100.2, 'kind': 'tool.error', 'name': 'search', 'call_id': 't1', 'payload': {'error': 'x'}},
        {'seq': 4, 'ts': 100.3, 'kind': 'agent.failed', 'name': 'bot', 'payload': {'error': 'gave up'}}]}
    s = imported(session_to_otlp(body))
    assert s.status == 'failed'


def test_status_consumers_see_the_failure():
    s = imported(batch(span(1, 'invoke_agent', 1, 9, status=ERROR, name='bot')))
    body = {'id': s.id, 'status': s.status, 'events': s.events, 'metadata': s.metadata}
    report = overview([body], status='failed')
    assert [r['id'] for r in report['sessions']] == [s.id]
    assert report['sessions'][0]['headline'].startswith('Failed after')
    assert session_success(build_trace(s.id, s.events, status=s.status)) is False


# Unchanged behaviour ---------------------------------------------------------------

def test_tool_error_inside_a_successful_run_stays_completed():
    s = imported(batch(span(1, 'invoke_agent', 1, 9, name='bot'),
                       span(2, 'execute_tool', 2, 3, parent=1, status=ERROR)))
    assert s.status == 'completed'


def test_failed_sub_agent_under_a_successful_root_stays_completed():
    s = imported(batch(span(1, 'invoke_agent', 1, 9, name='bot'),
                       span(2, 'invoke_agent', 2, 4, parent=1, status=ERROR, name='helper'),
                       span(3, 'invoke_agent', 5, 8, parent=1, name='helper')))
    assert s.status == 'completed'


def test_open_span_without_agent_error_stays_interrupted():
    s = imported(batch(span(1, 'invoke_agent', 1, 9, name='bot'), span(2, 'execute_tool', 2, None, parent=1)))
    assert s.status == 'interrupted'


def test_tool_only_trace_stays_completed():
    assert imported(batch(span(1, 'execute_tool', 1, 2, status=ERROR))).status == 'completed'


def test_timeline_status_on_plain_events():
    assert timeline_status([]) == 'completed'
    root_error = [{'kind': 'agent.before', 'call_id': 'a', 'parent_call_id': None},
                  {'kind': 'agent.error', 'call_id': 'a', 'parent_call_id': None}]
    assert timeline_status(root_error) == 'failed'
    # Parent outside this batch (another service's span): still the top of what was imported.
    foreign_parent = [{'kind': 'agent.error', 'call_id': 'a', 'parent_call_id': 'not-in-batch'}]
    assert timeline_status(foreign_parent) == 'failed'
