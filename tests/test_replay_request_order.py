"""Recorded replay serves overlapping tool calls in the order they were requested."""
import pytest

from backend.replay import export_fixture, records, replay_workflow
from backend.tracer import Tracer


def overlapping_session():
    """A starts, B starts, B ends, A ends: B completes first but A was asked for first."""
    t = Tracer()
    s = t.create()
    t.emit(s, 'tool.before', 'search', {'arguments': {'q': 'a'}})
    t.emit(s, 'tool.before', 'fetch', {'arguments': {'url': 'b'}})
    t.emit(s, 'tool.after', 'fetch', {'ok': True, 'body': 'B'})
    t.emit(s, 'tool.after', 'search', {'ok': True, 'hits': 1})
    return s


def test_records_are_in_request_order():
    calls = records(overlapping_session().events)
    assert [c['name'] for c in calls] == ['search', 'fetch']
    assert [c['source_seqs'] for c in calls] == [[1, 4], [2, 3]]


def test_workflow_that_calls_in_request_order_replays():
    fixture = {'schema_version': 1, 'calls': records(overlapping_session().events)}

    def application(tools):
        hits = tools.call('search', {'q': 'a'})['hits']
        body = tools.call('fetch', {'url': 'b'})['body']
        return hits, body

    assert replay_workflow(fixture, application) == (1, 'B')


def test_workflow_that_calls_in_completion_order_is_blocked():
    fixture = {'schema_version': 1, 'calls': records(overlapping_session().events)}

    def application(tools):
        tools.call('fetch', {'url': 'b'})
        tools.call('search', {'q': 'a'})

    with pytest.raises(ValueError, match='differ from recording'):
        replay_workflow(fixture, application)


def test_nested_overlap_keeps_request_order():
    t = Tracer()
    s = t.create()
    for name in ('a', 'b', 'c'):
        t.emit(s, 'tool.before', name, {'arguments': {'n': name}})
    for name in ('c', 'a', 'b'):
        t.emit(s, 'tool.after', name, {'ok': True})
    assert [c['name'] for c in records(s.events)] == ['a', 'b', 'c']


def test_sequential_calls_are_unchanged():
    t = Tracer()
    s = t.create()
    for name in ('a', 'b'):
        t.emit(s, 'tool.before', name, {'arguments': {}})
        t.emit(s, 'tool.after', name, {'ok': True})
    assert [c['name'] for c in records(s.events)] == ['a', 'b']


def test_exported_fixture_lists_calls_in_request_order():
    s = overlapping_session()
    first = records(s.events)[0]['call_id']
    fixture = export_fixture(s, [{'call_id': first, 'path': ['ok'], 'equals': True}])
    assert [c['name'] for c in fixture['calls']] == ['search', 'fetch']
