"""Unused tool results in the context efficiency report when one tool runs more than once."""
from backend.context import snapshot_context
from backend.efficiency import analyze


def _snap(seq, messages):
    return {'seq': seq, 'kind': 'context.snapshot', 'name': 'model',
            'payload': {'estimated_tokens': 1, 'messages': messages}}


def _tool_msg(mid, content, source='search', **extra):
    return {'id': mid, 'category': 'tool', 'source': source, 'content': content, 'estimated_tokens': 1, **extra}


def _after(seq, name='search', **extra):
    return {'seq': seq, 'kind': 'tool.after', 'name': name, 'payload': {'result': f'r{seq}'}, **extra}


def _unused(events):
    return [f['source_event_seq'] for f in analyze(events)['findings'] if f['kind'] == 'unused_tool_result']


def test_second_result_of_same_tool_missing_from_prompt_is_flagged():
    events = [_after(1), _snap(2, [_tool_msg('t1', 'result a')]),
              _after(3), _snap(4, [_tool_msg('t1', 'result a')])]
    assert _unused(events) == [3]


def test_both_results_in_prompt_are_not_flagged():
    events = [_after(1), _snap(2, [_tool_msg('t1', 'result a')]),
              _after(3), _snap(4, [_tool_msg('t1', 'result a'), _tool_msg('t2', 'result b')])]
    assert _unused(events) == []


def test_dropped_first_result_is_the_one_flagged():
    events = [_after(1), _after(2), _snap(3, [_tool_msg('t2', 'result b')])]
    assert _unused(events) == [1]


def test_parallel_results_in_one_prompt_are_not_flagged():
    events = [_after(1), _after(2), _snap(3, [_tool_msg('t1', 'result a'), _tool_msg('t2', 'result b')])]
    assert _unused(events) == []


def test_result_used_in_a_later_prompt_is_not_flagged():
    events = [_after(1), _snap(2, []), _snap(3, [_tool_msg('t1', 'result a')])]
    assert _unused(events) == []


def test_explicit_source_event_seq_decides():
    events = [_after(1), _snap(2, [_tool_msg('t1', 'result a', source_event_seq=1)]),
              _after(3), _snap(4, [_tool_msg('t1', 'result a', source_event_seq=1)])]
    assert _unused(events) == [3]


def test_explicit_link_to_another_label_still_counts():
    events = [_after(1), _snap(2, [_tool_msg('t1', 'result a', source='renamed', source_event_seq=1)])]
    assert _unused(events) == []


def test_explicit_tool_call_id_decides():
    events = [_after(1, call_id='call-1'), _after(2, call_id='call-2'),
              _snap(3, [_tool_msg('t1', 'result a', tool_call_id='call-2')])]
    assert _unused(events) == [1]


def test_identical_results_kept_twice_by_snapshot_context():
    class Recorder:
        def __init__(self):
            self.events = []

        def emit(self, session, kind, name, payload):
            event = {'seq': len(self.events) + 1, 'kind': kind, 'name': name, 'payload': payload}
            self.events.append(event)
            return event

    tracer = Recorder()
    tracer.emit(None, 'tool.after', 'run_tests', {'result': 'ok'})
    history = [{'id': 'tool-0', 'role': 'tool', 'content': 'ok'}]
    snapshot_context(tracer, None, 'model-1', history, provenance='run_tests')
    tracer.emit(None, 'tool.after', 'run_tests', {'result': 'ok'})
    snapshot_context(tracer, None, 'model-2', history, provenance='run_tests')
    assert _unused(tracer.events) == [3]
    history.append({'id': 'tool-1', 'role': 'tool', 'content': 'ok'})
    snapshot_context(tracer, None, 'model-3', history, provenance='run_tests')
    assert _unused(tracer.events) == []
