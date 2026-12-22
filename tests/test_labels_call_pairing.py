"""Call-level labels must cover one call, not every call that reused its call_id.

No FastAPI import here, so these run where the API test dependencies are missing.
"""
from backend import labels


def ev(seq, ts, kind, name, call_id):
    return {'seq': seq, 'ts': ts, 'kind': kind, 'name': name, 'call_id': call_id, 'payload': {}}


def reused_id_events():
    # The tracer only keeps ids unique among open calls: c1 ends, then a second call reuses c1.
    return [
        ev(1, 0.0, 'agent.start', 'agent', None),
        ev(2, 1.0, 'tool.before', 'search', 'c1'),
        ev(3, 1.5, 'tool.after', 'search', 'c1'),
        ev(4, 9.0, 'tool.before', 'search', 'c1'),
        ev(5, 20.0, 'tool.error', 'search', 'c1'),
    ]


def shared_id_events():
    # An llm call and the tool call it requested share one id.
    return [
        ev(1, 0.0, 'llm.before', 'gpt', 'x'),
        ev(2, 2.0, 'llm.after', 'gpt', 'x'),
        ev(3, 2.1, 'tool.before', 'search', 'x'),
        ev(4, 2.4, 'tool.after', 'search', 'x'),
    ]


def export_one(events, call_id, seq=None):
    if seq is None:
        lab = labels.make_label('s1', events, {'name': 'correct', 'value': True, 'call_id': call_id}, now=1.0)
    else:
        lab = labels.make_label('s1', events, {'name': 'correct', 'value': True, 'seq': seq}, now=1.0)
    return labels.export_rows([lab], {'s1': {'status': 'completed', 'events': events}})[0]


def test_reused_call_id_exports_only_the_labelled_call():
    row = export_one(reused_id_events(), 'c1')
    assert row['target']['seq'] == 2
    assert row['event_kinds'] == ['tool.before', 'tool.after']
    assert row['duration_ms'] == 500.0


def test_llm_and_tool_sharing_an_id_stay_apart():
    row = export_one(shared_id_events(), 'x')
    assert row['target']['kind'] == 'llm'
    assert row['event_kinds'] == ['llm.before', 'llm.after']
    assert row['duration_ms'] == 2000.0


def test_stored_target_picks_the_later_occurrence():
    # A label stored against the second call (seq 4), e.g. by a client that knows which call it means.
    events = reused_id_events()
    lab = {'id': 'l1', 'session_id': 's1', 'name': 'correct', 'value': False, 'data_type': 'boolean',
           'comment': None, 'author': None, 'created_at': 1.0,
           'target': {'type': 'call', 'seq': 4, 'call_id': 'c1', 'kind': 'tool', 'name': 'search'}}
    row = labels.export_rows([lab], {'s1': {'status': 'completed', 'events': events}})[0]
    assert row['event_kinds'] == ['tool.before', 'tool.error']
    assert row['duration_ms'] == 11000.0


def test_call_events_groups_occurrences_and_keeps_other_family_events_in_range():
    events = reused_id_events() + [ev(6, 21.0, 'tool.before', 'search', 'c1')]
    events.insert(2, ev(2.5, 1.2, 'guardrail.check', 'pii', 'c1'))  # inside the first call's seq range
    events.append(ev(30, 30.0, 'guardrail.check', 'pii', 'c1'))  # outside every call's range
    first = labels.call_events(events, 'tool', 'c1')
    assert [e['seq'] for e in first] == [2, 2.5, 3]
    assert [e['seq'] for e in labels.call_events(events, 'tool', 'c1', seq=5)] == [4, 5]
    assert [e['seq'] for e in labels.call_events(events, 'tool', 'c1', seq=6)] == [6]
    assert labels.call_events(events, 'tool', 'c1', seq=1) == []


def test_orphan_completion_after_an_ended_call_is_its_own_occurrence():
    events = [ev(1, 0.0, 'tool.before', 't', 'c'), ev(2, 1.0, 'tool.after', 't', 'c'),
              ev(3, 5.0, 'tool.after', 't', 'c')]
    assert [e['seq'] for e in labels.call_events(events, 'tool', 'c')] == [1, 2]
    assert [e['seq'] for e in labels.call_events(events, 'tool', 'c', seq=3)] == [3]


def test_single_call_and_event_targets_unchanged():
    events = [ev(1, 10.0, 'agent.start', 'agent', None), ev(2, 11.0, 'tool.before', 'search', 'c1'),
              ev(3, 11.5, 'tool.after', 'search', 'c1')]
    row = export_one(events, 'c1')
    assert row['event_kinds'] == ['tool.before', 'tool.after'] and row['duration_ms'] == 500.0
    row = export_one(events, None, seq=3)
    assert row['event_kinds'] == ['tool.after'] and row['duration_ms'] is None


def test_label_on_non_call_family_keeps_all_events_with_the_id():
    events = [ev(1, 0.0, 'agent.step', 'plan', 'k'), ev(2, 1.0, 'agent.step', 'plan', 'k')]
    row = export_one(events, 'k')
    assert row['event_kinds'] == ['agent.step', 'agent.step'] and row['duration_ms'] == 1000.0
