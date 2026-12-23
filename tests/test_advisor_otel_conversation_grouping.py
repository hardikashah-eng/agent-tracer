"""OTLP spans of one trace stay in one session when only some of them carry a conversation id."""
import copy

from backend.advisor import analyze_sessions
from backend.advisor.otel import spans_to_sessions


def _span(trace, span_id, name, attrs, start, end, parent=None):
    span = {'traceId': trace, 'spanId': span_id, 'name': name,
            'startTimeUnixNano': str(int(start * 1e9)), 'endTimeUnixNano': str(int(end * 1e9)),
            'attributes': [{'key': k, 'value': {'intValue': str(v)} if isinstance(v, int) else {'stringValue': v}}
                           for k, v in attrs.items()]}
    if parent:
        span['parentSpanId'] = parent
    return span


def _chat(trace, span_id, start, conv=None, parent=None):
    attrs = {'gen_ai.operation.name': 'chat', 'gen_ai.request.model': 'm', 'gen_ai.usage.input_tokens': 100,
             'gen_ai.usage.output_tokens': 10}
    if conv:
        attrs['gen_ai.conversation.id'] = conv
    return _span(trace, span_id, 'chat m', attrs, start, start + 1, parent)


def _tool(trace, span_id, start, conv=None, parent=None):
    attrs = {'gen_ai.operation.name': 'execute_tool', 'gen_ai.tool.name': 'search'}
    if conv:
        attrs['gen_ai.conversation.id'] = conv
    return _span(trace, span_id, 'execute_tool search', attrs, start, start + 0.5, parent)


def _export(spans):
    return {'resourceSpans': [{'scopeSpans': [{'spans': spans}]}]}


def _by_id(sessions):
    return {s['id']: [(e['kind'], e['name']) for e in s['events']] for s in sessions}


def test_spans_without_conversation_join_their_trace_conversation():
    export = _export([_chat('t1', 'a', 1, conv='conv-1'), _tool('t1', 'b', 3), _chat('t1', 'c', 4)])
    sessions = spans_to_sessions(export)
    assert [s['id'] for s in sessions] == ['conv-1']
    kinds = [k for k, _ in _by_id(sessions)['conv-1']]
    assert kinds == ['llm.before', 'llm.after', 'tool.before', 'tool.after', 'llm.before', 'llm.after']
    assert [e['seq'] for e in sessions[0]['events']] == [1, 2, 3, 4, 5, 6]


def test_conversation_on_a_later_span_still_claims_earlier_spans():
    export = _export([_tool('t1', 'b', 1), _chat('t1', 'a', 2, conv='conv-1')])
    assert [s['id'] for s in spans_to_sessions(export)] == ['conv-1']


def test_session_id_alias_is_used_the_same_way():
    chat = _span('t1', 'a', 'chat m', {'gen_ai.operation.name': 'chat', 'session.id': 'oi-session'}, 1, 2)
    export = _export([chat, _tool('t1', 'b', 3)])
    assert [s['id'] for s in spans_to_sessions(export)] == ['oi-session']


def test_trace_with_several_conversations_uses_each_spans_ancestor():
    export = _export([
        _span('t1', 'root', 'server', {}, 0, 20),
        _chat('t1', 'a1', 1, conv='conv-1', parent='root'),
        _tool('t1', 'a2', 2.5, parent='a1'),
        _chat('t1', 'b1', 5, conv='conv-2', parent='root'),
        _tool('t1', 'b2', 6.5, parent='b1'),
        _tool('t1', 'orphan', 9, parent='root'),
    ])
    sessions = _by_id(spans_to_sessions(export))
    assert set(sessions) == {'conv-1', 'conv-2', 't1'}
    assert [k for k, _ in sessions['conv-1']] == ['llm.before', 'llm.after', 'tool.before', 'tool.after']
    assert [k for k, _ in sessions['conv-2']] == ['llm.before', 'llm.after', 'tool.before', 'tool.after']
    assert sessions['t1'] == [('tool.before', 'search'), ('tool.after', 'search')]


def test_other_traces_and_traceless_spans_are_not_pulled_in():
    traceless = _tool(None, 'x', 7)
    del traceless['traceId']
    export = _export([_chat('t1', 'a', 1, conv='conv-1'), _tool('t2', 'b', 3), traceless])
    assert sorted(s['id'] for s in spans_to_sessions(export)) == ['conv-1', 't2', 'trace']


def test_input_export_is_not_modified():
    export = _export([_chat('t1', 'a', 1, conv='conv-1'), _tool('t1', 'b', 3)])
    before = copy.deepcopy(export)
    spans_to_sessions(export)
    assert export == before


def test_advisor_counts_one_session_for_a_partially_labelled_trace():
    export = _export([_chat('t1', 'a', 1, conv='conv-1'), _tool('t1', 'b', 3), _chat('t1', 'c', 4)])
    report = analyze_sessions(spans_to_sessions(export))
    assert report['summary']['sessions'] == 1


def test_own_otlp_export_round_trips_with_its_session_ids():
    from backend.otlp_export import sessions_to_otlp

    def run(sid):
        return {'id': sid, 'status': 'completed', 'events': [
            {'seq': 1, 'ts': 10.0, 'kind': 'llm.before', 'name': 'm', 'call_id': 'c1', 'payload': {}},
            {'seq': 2, 'ts': 11.0, 'kind': 'llm.after', 'name': 'm', 'call_id': 'c1',
             'payload': {'usage': {'input_tokens': 5, 'output_tokens': 1}}},
            {'seq': 3, 'ts': 12.0, 'kind': 'tool.before', 'name': 'search', 'call_id': 't1', 'payload': {}},
            {'seq': 4, 'ts': 13.0, 'kind': 'tool.after', 'name': 'search', 'call_id': 't1', 'payload': {}},
        ]}

    sessions = spans_to_sessions(sessions_to_otlp([run('run-1'), run('run-2')]))
    assert sorted(s['id'] for s in sessions) == ['run-1', 'run-2']
    assert all(len(s['events']) == 4 for s in sessions)
