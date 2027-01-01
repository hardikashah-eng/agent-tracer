"""One trace tree across agents and frameworks (TRC-11, W3C trace context part)."""
import json
from pathlib import Path

import pytest

from backend.otlp import parse_otlp
from backend.trace_tree import (build_traces, call_span_id, child_metadata, find_trace, format_traceparent,
                                parse_traceparent, render_text, session_trace, trace_for_session, traceparent_for)
from backend.trace_tree.__main__ import main as cli
from backend.tracer import Tracer

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'trace_tree' / 'three_agents.json'
OTEL_TRACE = '4bf92f3577b34da6a3ce929d0e0e4736'


# --- W3C traceparent -------------------------------------------------------------------------

def test_parses_the_spec_example():
    header = parse_traceparent('00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01')
    assert header.trace_id == OTEL_TRACE
    assert header.parent_id == '00f067aa0ba902b7'
    assert header.sampled


@pytest.mark.parametrize('value', [
    None, '', 42,
    '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7',             # no flags
    '00-4BF92F3577B34DA6A3CE929D0E0E4736-00f067aa0ba902b7-01',          # upper case
    '00-00000000000000000000000000000000-00f067aa0ba902b7-01',          # zero trace ID
    '00-4bf92f3577b34da6a3ce929d0e0e4736-0000000000000000-01',          # zero parent ID
    'ff-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01',          # forbidden version
    '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01-extra',    # v00 must be 55 chars
    '01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01x',         # later version, no dash
])
def test_rejects_invalid_headers(value):
    assert parse_traceparent(value) is None


def test_accepts_a_later_version_with_extra_fields_and_surrounding_spaces():
    header = parse_traceparent(' 01-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00-what-the-future-holds ')
    assert header.version == '01' and not header.sampled


def test_format_round_trips_and_validates():
    value = format_traceparent(OTEL_TRACE, '00f067aa0ba902b7', sampled=False)
    assert value == '00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-00'
    assert parse_traceparent(value).parent_id == '00f067aa0ba902b7'
    with pytest.raises(ValueError):
        format_traceparent('xyz', '00f067aa0ba902b7')


def test_span_ids_are_stable_and_keep_otlp_span_ids():
    assert call_span_id('s1', '00f067aa0ba902b7') == '00f067aa0ba902b7'
    derived = call_span_id('s1', 'call-1')
    assert len(derived) == 16 and derived == call_span_id('s1', 'call-1') != call_span_id('s2', 'call-1')


def test_session_trace_uses_header_else_session_id():
    sid = 'a' * 32
    assert session_trace(sid, {}) == (sid, 'session-id', None)
    hashed, source, _ = session_trace('not-hex', {})
    assert len(hashed) == 32 and source == 'session-id'
    header = format_traceparent(OTEL_TRACE, '00f067aa0ba902b7')
    assert session_trace(sid, {'traceparent': header}) == (OTEL_TRACE, 'traceparent', '00f067aa0ba902b7')
    # An invalid header is ignored, as the spec says, so the session starts its own trace.
    assert session_trace(sid, {'traceparent': 'garbage'})[1] == 'session-id'


def test_child_metadata_keeps_only_a_valid_header():
    header = format_traceparent(OTEL_TRACE, '00f067aa0ba902b7')
    assert child_metadata(header, {'agent': 'coder', 'port': 8000}) == {
        'agent': 'coder', 'port': '8000', 'traceparent': header}
    assert child_metadata('garbage', {'traceparent': 'stale'}) == {}


def test_a_child_of_a_called_agent_keeps_the_callers_trace_id():
    header = traceparent_for('b' * 32, 'call-7', {'traceparent': format_traceparent(OTEL_TRACE, '1' * 16)})
    assert parse_traceparent(header).trace_id == OTEL_TRACE


# --- stitching -------------------------------------------------------------------------------

def otlp_orchestrator(tracer):
    """A LangGraph-style orchestrator traced with OpenTelemetry GenAI spans and imported over OTLP."""
    def span(sid, operation, name_key, name, start, end, parent=None):
        item = {'traceId': OTEL_TRACE, 'spanId': sid, 'startTimeUnixNano': str(start * 10**9),
                'endTimeUnixNano': str(end * 10**9), 'attributes': [
                    {'key': 'gen_ai.operation.name', 'value': {'stringValue': operation}},
                    {'key': name_key, 'value': {'stringValue': name}}]}
        if parent:
            item['parentSpanId'] = parent
        return item
    document = {'resourceSpans': [{'scopeSpans': [{'spans': [
        span('a000000000000001', 'invoke_agent', 'gen_ai.agent.name', 'orchestrator', 100, 130),
        span('a000000000000002', 'chat', 'gen_ai.request.model', 'gpt-4o', 101, 102, 'a000000000000001'),
        span('a000000000000003', 'execute_tool', 'gen_ai.tool.name', 'a2a.send_message', 103, 129, 'a000000000000001'),
    ]}]}]}
    [session] = tracer.import_timelines(parse_otlp(document))
    return session


def three_agent_run():
    """Orchestrator (OTLP) -> researcher (A2A, crewai SDK) -> coder (A2A, crewai SDK) and a sibling reviewer."""
    tracer = Tracer(store=None, redaction='secrets')
    orchestrator = otlp_orchestrator(tracer)
    # The orchestrator's A2A tool call sent this header; the researcher records it on connect.
    incoming = format_traceparent(OTEL_TRACE, 'a000000000000003')
    researcher = tracer.create(child_metadata(incoming, {'agent': 'researcher', 'framework': 'crewai'}))
    tracer.emit(researcher, 'agent.start', 'researcher')
    tracer.emit(researcher, 'llm.before', 'claude', {'call_id': 'r-llm'})
    tracer.emit(researcher, 'llm.after', 'claude', {'call_id': 'r-llm'})
    tracer.emit(researcher, 'tool.before', 'handoff_to_coder', {'call_id': 'r-handoff'})
    coder = tracer.create(child_metadata(traceparent_for(researcher.id, 'r-handoff', researcher.metadata),
                                         {'agent': 'coder', 'framework': 'crewai'}))
    tracer.emit(coder, 'tool.before', 'run_tests', {'call_id': 'c-tests'})
    tracer.emit(coder, 'tool.error', 'run_tests', {'call_id': 'c-tests', 'error': 'exit 1'})
    tracer.emit(coder, 'agent.failed', 'coder')
    tracer.emit(researcher, 'tool.after', 'handoff_to_coder', {'call_id': 'r-handoff'})
    tracer.emit(researcher, 'agent.completed', 'researcher')
    unrelated = tracer.create({'agent': 'solo'})
    tracer.emit(unrelated, 'tool.before', 'ls', {'call_id': 'x'})
    bodies = [{'id': s.id, 'status': s.status, 'events': s.events, 'metadata': s.metadata}
              for s in (coder, unrelated, researcher, orchestrator)]  # input order must not matter
    return bodies, orchestrator, researcher, coder, unrelated


def _find(node, predicate):
    if predicate(node):
        return node
    for child in node['children']:
        if (hit := _find(child, predicate)) is not None:
            return hit
    return None


def test_three_agents_and_two_frameworks_render_as_one_tree():
    bodies, orchestrator, researcher, coder, unrelated = three_agent_run()
    traces = build_traces(bodies)
    multi = [t for t in traces if t['multi_agent']]
    assert len(multi) == 1
    trace = multi[0]
    assert trace['trace_id'] == OTEL_TRACE
    assert [r['session_id'] for r in trace['roots']] == [orchestrator.id]
    assert set(trace['sessions']) == {orchestrator.id, researcher.id, coder.id}
    assert trace['agents'] == ['coder', 'orchestrator', 'researcher']
    assert trace['frameworks'] == ['crewai', 'otlp-genai']
    assert trace['warnings'] == []
    # Every handoff is in the tree, under the call that made it.
    root = trace['roots'][0]
    a2a = _find(root, lambda n: n['type'] == 'call' and n['name'] == 'a2a.send_message')
    assert a2a['span_id'] == 'a000000000000003'
    assert [c['session_id'] for c in a2a['children'] if c['type'] == 'session'] == [researcher.id]
    handoff = _find(root, lambda n: n['type'] == 'call' and n['name'] == 'handoff_to_coder')
    assert [c['session_id'] for c in handoff['children']] == [coder.id]
    failed = _find(root, lambda n: n['type'] == 'call' and n['name'] == 'run_tests')
    assert failed['status'] == 'error'
    assert [(h['from_name'], h['to_agent'], h['matched_by']) for h in trace['handoffs']] == [
        ('a2a.send_message', 'researcher', 'span-id'), ('handoff_to_coder', 'coder', 'trace-id')]
    # The session that nobody called stays its own trace.
    solo = trace_for_session(bodies, unrelated.id)
    assert solo['sessions'] == [unrelated.id] and not solo['multi_agent']
    assert find_trace(bodies, OTEL_TRACE)['sessions'] == trace['sessions']


def test_the_tree_is_the_same_for_any_input_order():
    bodies = three_agent_run()[0]
    forward = {t['trace_id']: t for t in build_traces(bodies)}
    backward = {t['trace_id']: t for t in build_traces(bodies[::-1])}
    assert forward == backward


def test_render_text_shows_agents_frameworks_and_calls():
    bodies, *_ = three_agent_run()
    text = render_text(find_trace(bodies, OTEL_TRACE))
    assert text.splitlines()[0].startswith(f'trace {OTEL_TRACE}: 3 session(s), 2 handoff(s)')
    assert '+- agent orchestrator [otlp-genai]' in text
    assert '    +- agent researcher [crewai]' in text
    assert 'tool run_tests error' in text
    assert text.isascii()


def test_a_header_for_an_unrecorded_caller_is_a_warning_not_an_error():
    header = format_traceparent(OTEL_TRACE, 'f' * 16)
    bodies = [{'id': 'c' * 32, 'status': 'completed', 'metadata': {'traceparent': header}, 'events': []},
              {'id': 'd' * 32, 'status': 'completed', 'metadata': {'traceparent': header}, 'events': []}]
    [trace] = build_traces(bodies)
    # Two agents called by the same untraced caller share its trace ID, as sibling roots.
    assert trace['trace_id'] == OTEL_TRACE and len(trace['roots']) == 2 and trace['multi_agent']
    assert len(trace['warnings']) == 2 and 'is not in any recorded session' in trace['warnings'][0]


def test_an_ambiguous_parent_span_is_not_guessed():
    span = '3' * 16
    callers = [{'id': sid, 'status': 'completed', 'metadata': {},
                'events': [{'seq': 1, 'ts': 1.0, 'kind': 'tool.before', 'name': 'send', 'call_id': span}]}
               for sid in ('4' * 32, '5' * 32)]
    child = {'id': '6' * 32, 'status': 'completed', 'metadata': {'traceparent': format_traceparent(OTEL_TRACE, span)},
             'events': []}
    traces = build_traces(callers + [child])
    assert not any(t['handoffs'] for t in traces)
    assert any('more than one session' in w for t in traces for w in t['warnings'])


def test_a_header_from_a_different_trace_is_not_stitched():
    parent = {'id': 'e' * 32, 'status': 'completed', 'metadata': {'traceparent': format_traceparent(OTEL_TRACE, '1' * 16)},
              'events': [{'seq': 1, 'ts': 1.0, 'kind': 'tool.before', 'name': 'call', 'call_id': '2' * 16}]}
    other = '9' * 32
    child = {'id': 'f' * 32, 'status': 'completed', 'metadata': {'traceparent': format_traceparent(other, '2' * 16)},
             'events': []}
    traces = {t['trace_id']: t for t in build_traces([parent, child])}
    assert set(traces) == {OTEL_TRACE, other}
    assert traces[other]['warnings'] and not traces[other]['handoffs']


def test_handoff_cycles_are_cut_with_a_warning():
    a, b = 'a' * 32, 'b' * 32
    bodies = [
        {'id': a, 'status': 'completed', 'metadata': {'traceparent': format_traceparent(OTEL_TRACE, call_span_id(b, 'cb'))},
         'events': [{'seq': 1, 'ts': 1.0, 'kind': 'tool.before', 'name': 'ask_b', 'call_id': 'ca'}]},
        {'id': b, 'status': 'completed', 'metadata': {'traceparent': format_traceparent(OTEL_TRACE, call_span_id(a, 'ca'))},
         'events': [{'seq': 1, 'ts': 2.0, 'kind': 'tool.before', 'name': 'ask_a', 'call_id': 'cb'}]},
    ]
    traces = build_traces(bodies)
    [trace] = traces
    assert len(trace['handoffs']) == 1 and len(trace['roots']) == 1
    assert any('cycle' in w for w in trace['warnings'])


def test_call_parent_loops_inside_a_session_do_not_hang():
    events = [{'seq': i, 'ts': float(i), 'kind': 'tool.before', 'name': n, 'call_id': c, 'parent_call_id': p}
              for i, (n, c, p) in enumerate([('a', 'A', 'B'), ('b', 'B', 'C'), ('c', 'C', 'B')], 1)]
    [trace] = build_traces([{'id': '1' * 32, 'status': 'completed', 'metadata': {}, 'events': events}])
    root = trace['roots'][0]
    assert trace['span_count'] == 3
    assert _find(root, lambda n: n.get('call_id') == 'A') is not None


def test_bad_bodies_are_skipped():
    assert build_traces([None, {'events': []}, 'x']) == []
    [trace] = build_traces([{'id': 7, 'events': [None, {'kind': 3}], 'metadata': 'oops'}])
    assert trace['sessions'] == ['7'] and trace['span_count'] == 0


def test_the_header_survives_default_redaction():
    tracer = Tracer(store=None, redaction='secrets')
    header = format_traceparent(OTEL_TRACE, '00f067aa0ba902b7')
    assert tracer.create(child_metadata(header)).metadata['traceparent'] == header


# --- example and CLI ---------------------------------------------------------------------------

def test_example_file_is_one_three_agent_tree():
    sessions = json.loads(EXAMPLE.read_text(encoding='utf-8'))
    [trace] = [t for t in build_traces(sessions) if t['multi_agent']]
    assert len(trace['sessions']) == 3 and len(trace['frameworks']) == 2 and len(trace['handoffs']) == 2
    assert trace['warnings'] == []


def test_cli_prints_the_tree_and_json(capsys):
    assert cli([str(EXAMPLE)]) == 0
    out = capsys.readouterr().out
    assert 'handoff(s)' in out and '+- agent' in out
    assert cli([str(EXAMPLE), '--json']) == 0
    assert json.loads(capsys.readouterr().out)[0]['multi_agent']
    assert cli([str(EXAMPLE), '--trace', '0' * 31 + '1']) == 1


def test_cli_reads_a_database(tmp_path, capsys):
    from backend.storage import SQLiteStore
    bodies, *_ = three_agent_run()
    db = tmp_path / 'traces.sqlite3'
    tracer = Tracer(store=SQLiteStore(db), redaction='secrets')
    tracer.import_recorded(bodies)
    tracer.store.close()
    assert cli(['--db', str(db), '--session', bodies[0]['id']]) == 0
    assert f'trace {OTEL_TRACE}' in capsys.readouterr().out
    assert cli(['--db', str(tmp_path / 'missing.sqlite3')]) == 2
