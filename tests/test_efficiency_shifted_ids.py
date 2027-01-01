"""Context efficiency findings when default message ids shift between snapshots.

snapshot_context gives a message without an id the default `{role}-{position}`.
When the start of a prompt is dropped (sliding window, truncation), kept messages
take ids that older, different messages had. These tests pin that such a shift is
read as removal of the dropped messages, not as edits of the kept ones.
"""
from backend.context import snapshot_context
from backend.efficiency import analyze


class _Tracer:
    def __init__(self):
        self.events = []

    def emit(self, session, kind, name, payload):
        event = {'seq': len(self.events) + 1, 'kind': kind, 'name': name, 'payload': payload}
        self.events.append(event)
        return event


CONVERSATION = [
    {'role': 'user', 'content': 'Please refactor the parser module for speed and clarity.'},
    {'role': 'assistant', 'content': 'I will start by profiling the tokenizer hot path today.'},
    {'role': 'user', 'content': 'Also keep the public API stable for downstream callers.'},
    {'role': 'assistant', 'content': 'Understood, public signatures stay unchanged in this refactor.'},
]


def _kinds(result, kind):
    return [f['message_id'] for f in result['findings'] if f['kind'] == kind]


def test_sliding_window_is_removal_not_modification():
    t = _Tracer()
    snapshot_context(t, None, 'call-1', CONVERSATION)
    newer = {'role': 'user', 'content': 'Now add benchmarks for the new code path please.'}
    snapshot_context(t, None, 'call-2', CONVERSATION[2:] + [newer])
    result = analyze(t.events)
    assert _kinds(result, 'message_modified') == []
    # The two dropped messages had ids user-0 and assistant-1 in the first prompt;
    # assistant-3 is still sent (now as assistant-1) and must not be reported gone.
    assert sorted(_kinds(result, 'context_removed')) == ['assistant-1', 'user-0']


def test_kept_large_tool_output_is_not_reported_again_after_a_shift():
    t = _Tracer()
    big = {'role': 'tool', 'source': 'search', 'content': 'result line ' * 60}
    snapshot_context(t, None, 'call-1', [CONVERSATION[0], big])
    snapshot_context(t, None, 'call-2', [big, CONVERSATION[1]])
    result = analyze(t.events, large_tool_tokens=100)
    # Flagged once, when it entered the prompt; the second prompt adds nothing new.
    assert [f['snapshot_seq'] for f in result['findings'] if f['kind'] == 'large_tool_output'] == [1]
    assert _kinds(result, 'message_modified') == []
    assert _kinds(result, 'context_removed') == ['user-0']


def test_explicit_ids_still_report_edits_and_removals():
    def snap(seq, messages):
        return {'seq': seq, 'kind': 'context.snapshot', 'name': f's{seq}',
                'payload': {'messages': [dict(m, estimated_tokens=1) for m in messages]}}
    events = [
        snap(1, [{'id': 'sys', 'role': 'system', 'content': 'v1 rules'},
                 {'id': 'q', 'role': 'user', 'content': 'question'},
                 {'id': 'old', 'role': 'user', 'content': 'stale note'}]),
        snap(2, [{'id': 'sys', 'role': 'system', 'content': 'v2 rules'},
                 {'id': 'q', 'role': 'user', 'content': 'question'}]),
    ]
    result = analyze(events)
    assert _kinds(result, 'message_modified') == ['sys']
    assert _kinds(result, 'context_removed') == ['old']


def test_non_text_content_in_ingested_snapshots_does_not_crash():
    events = [
        {'seq': 1, 'kind': 'context.snapshot', 'name': 'a',
         'payload': {'messages': [{'id': 'm', 'content': {'k': [1, 2]}}]}},
        {'seq': 2, 'kind': 'context.snapshot', 'name': 'b',
         'payload': {'messages': [{'id': 'm', 'content': {'k': [1, 2, 3]}}]}},
    ]
    result = analyze(events)
    assert _kinds(result, 'message_modified') == ['m']
    assert _kinds(result, 'context_removed') == []
