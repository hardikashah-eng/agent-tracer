"""OTLP export gives every call its own span ID, even when call IDs repeat.

The OTLP data model identifies a span by (trace_id, span_id), so span IDs must be unique within
a trace. Agent Tracer accepts a call ID again once the earlier call with it has ended, and keys
calls by (family, call_id), so an llm and a tool call may share one. No FastAPI needed here.
"""
from backend.otlp import parse_otlp
from backend.otlp_export import session_to_otlp


def _event(seq, kind, name, call_id=None, parent=None):
    return {'seq': seq, 'ts': 1_700_000_000.0 + seq, 'kind': kind, 'name': name,
            'call_id': call_id, 'parent_call_id': parent, 'payload': {}}


def _spans(events):
    doc = session_to_otlp({'id': 's1', 'status': 'completed', 'events': events})
    return doc, doc['resourceSpans'][0]['scopeSpans'][0]['spans']


def _calls(timeline):
    return [(e['kind'], e['name']) for e in timeline if e['kind'].startswith(('llm.', 'tool.'))]


def _assert_well_formed(spans):
    ids = [s['spanId'] for s in spans]
    assert len(ids) == len(set(ids)), 'span IDs repeat within one trace'
    known = set(ids)
    for s in spans:
        if 'parentSpanId' in s:
            assert s['parentSpanId'] in known and s['parentSpanId'] != s['spanId']


def test_reused_tool_call_id_gives_two_spans_that_load_back():
    events = [_event(1, 'agent.start', 'agent'),
              _event(2, 'tool.before', 'search', 'call_0'), _event(3, 'tool.after', 'search', 'call_0'),
              _event(4, 'tool.before', 'read_file', 'call_0'), _event(5, 'tool.after', 'read_file', 'call_0'),
              _event(6, 'agent.completed', 'agent')]
    doc, spans = _spans(events)
    _assert_well_formed(spans)
    timeline = parse_otlp(doc)[0]  # raised "Duplicate span ID" before the fix
    assert _calls(timeline) == [
        ('tool.before', 'search'), ('tool.after', 'search'), ('tool.before', 'read_file'), ('tool.after', 'read_file')]


def test_llm_and_tool_call_sharing_an_id_get_separate_spans():
    events = [_event(1, 'llm.before', 'gpt-x', 'step-1'), _event(2, 'llm.after', 'gpt-x', 'step-1'),
              _event(3, 'tool.before', 'run', 'step-1'), _event(4, 'tool.after', 'run', 'step-1')]
    doc, spans = _spans(events)
    _assert_well_formed(spans)
    assert len(_calls(parse_otlp(doc)[0])) == 4


def test_child_attaches_to_the_latest_earlier_call_with_the_parent_id():
    events = [_event(1, 'llm.before', 'm', 'turn'), _event(2, 'llm.after', 'm', 'turn'),
              _event(3, 'tool.before', 'first', 't1', parent='turn'), _event(4, 'tool.after', 'first', 't1'),
              _event(5, 'llm.before', 'm', 'turn'), _event(6, 'llm.after', 'm', 'turn'),
              _event(7, 'tool.before', 'second', 't2', parent='turn'), _event(8, 'tool.after', 'second', 't2')]
    _, spans = _spans(events)
    _assert_well_formed(spans)
    chats = [s for s in spans if s['name'] == 'chat m']
    by_name = {s['name']: s for s in spans}
    assert len(chats) == 2
    assert by_name['execute_tool first']['parentSpanId'] == chats[0]['spanId']
    assert by_name['execute_tool second']['parentSpanId'] == chats[1]['spanId']


def test_a_call_naming_itself_as_parent_is_not_its_own_parent():
    events = [_event(1, 'tool.before', 'loop', 'x', parent='x'), _event(2, 'tool.after', 'loop', 'x')]
    doc, spans = _spans(events)
    _assert_well_formed(spans)
    tool = next(s for s in spans if s['name'] == 'execute_tool loop')
    assert tool['parentSpanId'] == spans[0]['spanId']  # the root invoke_agent span
    assert _calls(parse_otlp(doc)[0]) == [('tool.before', 'loop'), ('tool.after', 'loop')]  # raised "Cyclic span parent links" before the fix


def test_unique_call_ids_keep_their_span_and_parent_links():
    events = [_event(1, 'llm.before', 'm', 'c1'), _event(2, 'llm.after', 'm', 'c1'),
              _event(3, 'tool.before', 'run', 't1', parent='c1'), _event(4, 'tool.after', 'run', 't1')]
    _, spans = _spans(events)
    _assert_well_formed(spans)
    chat, tool = spans[1], spans[2]
    assert tool['parentSpanId'] == chat['spanId'] and chat['parentSpanId'] == spans[0]['spanId']
