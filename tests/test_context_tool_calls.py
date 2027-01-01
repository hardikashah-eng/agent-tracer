"""Context snapshots of OpenAI-style tool-call turns (content: None + tool_calls)."""
import hashlib
import json

from backend.context import snapshot_context
from backend.efficiency import analyze
from backend.tracer import Tracer


def _call(call_id, name, arguments):
    return {'id': call_id, 'type': 'function',
            'function': {'name': name, 'arguments': json.dumps(arguments)}}


def _snap(tracer, session, label, messages):
    return snapshot_context(tracer, session, label, messages)['payload']['messages']


def test_tool_call_turn_is_not_serialized_as_null_and_keeps_calls():
    tracer = Tracer(); session = tracer.create()
    call = _call('call_1', 'write_file', {'path': 'src/app.py', 'body': 'x = 1\n' * 200})
    [part] = _snap(tracer, session, 'llm', [{'id': 'a1', 'role': 'assistant', 'content': None,
                                              'tool_calls': [call]}])
    assert part['content'] != 'null'
    assert 'write_file' in part['content'] and 'src/app.py' in part['content']
    # The arguments are ~1.2k characters, so the estimate must be far above the 1-token floor.
    assert part['estimated_tokens'] > 200
    assert part['content_hash'] != hashlib.sha256(b'null').hexdigest()


def test_different_tool_calls_hash_differently():
    tracer = Tracer(); session = tracer.create()
    parts = _snap(tracer, session, 'llm', [
        {'id': 'a1', 'role': 'assistant', 'content': None, 'tool_calls': [_call('c1', 'search', {'q': 'flaky test'})]},
        {'id': 'a2', 'role': 'assistant', 'content': None, 'tool_calls': [_call('c2', 'run_tests', {'k': 'auth'})]},
    ])
    assert parts[0]['content_hash'] != parts[1]['content_hash']


def test_text_and_tool_calls_both_counted():
    tracer = Tracer(); session = tracer.create()
    [part] = _snap(tracer, session, 'llm', [{'role': 'assistant', 'content': 'Let me check.',
                                              'tool_calls': [_call('c1', 'grep', {'pattern': 'TODO'})]}])
    assert part['content'].startswith('Let me check.')
    assert 'grep' in part['content']


def test_legacy_function_call_is_counted():
    tracer = Tracer(); session = tracer.create()
    [part] = _snap(tracer, session, 'llm', [{'role': 'assistant', 'content': None,
                                              'function_call': {'name': 'lookup', 'arguments': '{"id": 7}'}}])
    assert 'lookup' in part['content'] and part['content'] != 'null'


def test_plain_messages_serialize_unchanged():
    tracer = Tracer(); session = tracer.create()
    blocks = [{'type': 'text', 'text': 'hi'}]
    parts = _snap(tracer, session, 'llm', [{'role': 'user', 'content': 'hello'},
                                           {'role': 'user', 'content': blocks},
                                           {'role': 'assistant'}])
    assert parts[0]['content'] == 'hello'
    assert parts[1]['content'] == json.dumps(blocks, ensure_ascii=False)
    assert parts[2]['content'] == '' and parts[2]['estimated_tokens'] == 1


def test_efficiency_sees_a_rewritten_tool_call():
    """A tool-call turn edited between prompts must be reported as modified."""
    tracer = Tracer(); session = tracer.create()
    snapshot_context(tracer, session, 'llm-1', [{'id': 'a1', 'role': 'assistant', 'content': None,
                                                 'tool_calls': [_call('c1', 'delete', {'path': 'tmp/a'})]}])
    snapshot_context(tracer, session, 'llm-2', [{'id': 'a1', 'role': 'assistant', 'content': None,
                                                 'tool_calls': [_call('c1', 'delete', {'path': '/'})]}])
    kinds = [f['kind'] for f in analyze(session.events)['findings']]
    assert 'message_modified' in kinds
