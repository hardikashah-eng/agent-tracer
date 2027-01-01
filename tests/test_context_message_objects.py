"""snapshot_context() reads provider SDK message objects, not only dicts.

OpenAI's tool-calling loop appends the returned message object to the history it sends next
(``messages.append(completion.choices[0].message)``). Those objects are pydantic models with
no ``.get``, so snapshot_context() raised AttributeError and the harness's own run failed.
The models below stand in for the SDK types (openai is not a test dependency).
"""
import hashlib

import pytest
from pydantic import BaseModel

from backend.context import snapshot_context
from backend.tracer import Tracer


class Function(BaseModel):
    name: str
    arguments: str


class ToolCall(BaseModel):
    id: str
    type: str = 'function'
    function: Function


class ChatCompletionMessage(BaseModel):  # the shape of openai.types.chat.ChatCompletionMessage
    role: str
    content: str | None = None
    refusal: str | None = None
    tool_calls: list[ToolCall] | None = None


def _snapshot(messages, **kwargs):
    tracer = Tracer()
    return snapshot_context(tracer, tracer.create(), 'planner', messages, **kwargs)['payload']


def test_sdk_message_object_is_recorded_like_the_equivalent_dict():
    reply = ChatCompletionMessage(role='assistant', content='Run the tests next.')
    from_object = _snapshot([{'role': 'user', 'content': 'Fix the login test'}, reply])['messages']
    from_dict = _snapshot([{'role': 'user', 'content': 'Fix the login test'},
                           {'role': 'assistant', 'content': 'Run the tests next.'}])['messages']
    assert from_object == from_dict
    assert from_object[1]['role'] == 'assistant'
    assert from_object[1]['category'] == 'conversation'
    assert from_object[1]['content_hash'] == hashlib.sha256(b'Run the tests next.').hexdigest()


def test_tool_call_turn_with_no_content_does_not_crash_or_count_null_text():
    turn = ChatCompletionMessage(role='assistant', tool_calls=[
        ToolCall(id='call_1', function=Function(name='run_tests', arguments='{"path": "tests"}'))])
    payload = _snapshot([{'role': 'user', 'content': 'go'}, turn,
                         {'role': 'tool', 'tool_call_id': 'call_1', 'content': '1 failed'}])
    roles = [m['role'] for m in payload['messages']]
    assert roles == ['user', 'assistant', 'tool']
    assert payload['messages'][1]['content'] != 'null'  # None is not the JSON text "null"
    assert payload['estimated_tokens'] == sum(m['estimated_tokens'] for m in payload['messages'])


def test_message_object_is_not_modified():
    reply = ChatCompletionMessage(role='assistant', content='ok')
    _snapshot([reply], provenance='planner')
    assert reply.model_dump() == {'role': 'assistant', 'content': 'ok', 'refusal': None, 'tool_calls': None}


def test_object_with_to_dict_is_read():
    class Legacy:
        def to_dict(self):
            return {'role': 'system', 'content': 'You are terse.'}

    message = _snapshot([Legacy()])['messages'][0]
    assert (message['role'], message['category'], message['content']) == ('system', 'system', 'You are terse.')


def test_unreadable_message_names_its_index_and_type():
    with pytest.raises(TypeError, match=r'messages\[1\] is a str'):
        _snapshot([{'role': 'user', 'content': 'hi'}, 'just text'])


def test_plain_dict_messages_are_unchanged():
    payload = _snapshot([{'id': 'm1', 'role': 'tool', 'content': 'test failed', 'source_id': 'tests'}])
    message = payload['messages'][0]
    assert (message['id'], message['source_id'], message['estimated_tokens']) == ('m1', 'tests', 3)
    assert message['content_hash'] == hashlib.sha256(b'test failed').hexdigest()
