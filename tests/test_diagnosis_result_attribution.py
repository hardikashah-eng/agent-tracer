"""Tool-result attribution in diagnose(): explicit links win over tool-name matching.

No FastAPI imports, so this runs where the API extras are not installed.
"""
from backend.context import snapshot_context
from backend.diagnosis import diagnose
from backend.tracer import Tracer


def ev(seq, kind, payload=None, name='search', call_id=None):
    return dict(seq=seq, kind=kind, name=name, call_id=call_id, payload=payload or {})


def unattributed(events):
    return sorted(h['id'] for h in diagnose(events)['hypotheses'] if h['id'].startswith('unattributed_result_'))


def twice_called(messages):
    return [ev(1, 'tool.before', call_id='c1'), ev(2, 'tool.after', call_id='c1'),
            ev(3, 'tool.before', call_id='c2'), ev(4, 'tool.after', call_id='c2'),
            ev(5, 'context.snapshot', {'messages': messages}, name='prompt')]


def test_second_call_of_same_tool_is_flagged_when_prompt_cites_only_the_first_by_seq():
    events = twice_called([{'id': 't1', 'role': 'tool', 'source': 'search', 'source_event_seq': 2}])
    assert unattributed(events) == ['unattributed_result_4']


def test_second_call_is_flagged_when_prompt_cites_only_the_first_by_tool_call_id():
    events = twice_called([{'id': 't1', 'role': 'tool', 'source': 'search', 'tool_call_id': 'c1'}])
    assert unattributed(events) == ['unattributed_result_4']


def test_result_linked_by_seq_is_attributed_even_with_another_source_label():
    events = [ev(1, 'tool.after', call_id='c1'),
              ev(2, 'context.snapshot', {'messages': [{'id': 't', 'role': 'tool', 'source': 'retriever',
                                                       'source_event_seq': 1}]}, name='prompt')]
    assert unattributed(events) == []


def test_both_results_cited_and_name_only_fallback_still_work():
    both = twice_called([{'id': 'a', 'source': 'search', 'source_event_seq': 2},
                         {'id': 'b', 'source': 'search', 'source_event_seq': 4}])
    assert unattributed(both) == []
    # Messages with no explicit link keep the old name-based behaviour.
    assert unattributed(twice_called([{'id': 'a', 'source': 'search'}])) == []
    assert unattributed(twice_called([{'id': 'a', 'source': 'other'}])) == ['unattributed_result_2', 'unattributed_result_4']


def test_end_to_end_through_tracer_and_snapshot_context():
    tracer = Tracer()
    s = tracer.create()
    tracer.emit(s, 'tool.before', 'search', {'arguments': {'q': 'a'}})
    first = tracer.emit(s, 'tool.after', 'search', {'result': 'A'})
    tracer.emit(s, 'tool.before', 'search', {'arguments': {'q': 'b'}})
    second = tracer.emit(s, 'tool.after', 'search', {'result': 'B'})
    snapshot_context(tracer, s, 'prompt', [
        {'role': 'tool', 'content': 'A', 'source': 'search', 'source_event_seq': first['seq']}])
    assert unattributed(s.events) == [f"unattributed_result_{second['seq']}"]
