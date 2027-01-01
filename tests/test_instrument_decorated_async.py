"""Async create() behind a synchronous decorator, as the real OpenAI and Anthropic SDKs ship it.

Both SDKs wrap ``AsyncCompletions.create`` / ``AsyncMessages.create`` in ``required_args``, a
plain ``functools.wraps`` function that returns the coroutine. ``inspect.iscoroutinefunction``
is False on that wrapper, so the instrumentation must not treat the call as synchronous.
No FastAPI, no pytest-asyncio, no network.
"""
import asyncio
import functools
import inspect
import types
from types import SimpleNamespace as NS

import pytest

from backend.instrument import TracerSink, _Recorder, _wrap, autoinstrument, instrument, unpatch_all
from backend.tracer import Tracer


def required_args(*variants):
    """Same shape as openai._utils.required_args / anthropic._utils.required_args."""
    def inner(func):
        @functools.wraps(func)
        def wrapper(*args, **kwargs):
            return func(*args, **kwargs)
        return wrapper
    return inner


class RateLimitError(Exception):
    pass


def message():
    return NS(id='msg_1', model='claude-sonnet-4-5', stop_reason='end_turn', content=[NS(type='text', text='Hi')],
              usage=NS(input_tokens=10, cache_read_input_tokens=0, cache_creation_input_tokens=0, output_tokens=4))


def stream_events():
    return [NS(type='message_start', message=NS(model='claude-haiku', usage=NS(input_tokens=5, output_tokens=1))),
            NS(type='message_delta', delta=NS(stop_reason='end_turn'), usage=NS(output_tokens=7)),
            NS(type='message_stop')]


class AsyncIter:
    def __init__(self, items):
        self.items = list(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.items:
            raise StopAsyncIteration
        return self.items.pop(0)


class AsyncMessages:
    @required_args(['max_tokens', 'messages', 'model'], ['max_tokens', 'messages', 'model', 'stream'])
    async def create(self, **kwargs):
        await asyncio.sleep(0)
        if kwargs.get('fail'):
            raise RateLimitError('429 rate limited')
        if kwargs.get('stream'):
            return AsyncIter(stream_events())
        return message()


def llm_events(s):
    return [e for e in s.events if e['kind'].startswith('llm.')]


def traced_client():
    tracer = Tracer()
    s = tracer.create()
    return s, instrument(NS(messages=AsyncMessages()), session=s, tracer=tracer)


def test_the_fake_matches_the_sdk_shape():
    assert not inspect.iscoroutinefunction(AsyncMessages.create)
    assert inspect.iscoroutinefunction(inspect.unwrap(AsyncMessages.create))


def test_decorated_async_call_records_usage_after_the_await():
    s, client = traced_client()

    async def run():
        call = client.messages.create(model='claude', max_tokens=5, messages=[])
        assert [e['kind'] for e in llm_events(s)] == []  # nothing is recorded before the request runs
        return await call

    result = asyncio.run(run())
    assert result.id == 'msg_1'
    before, after = llm_events(s)
    assert (before['kind'], after['kind']) == ('llm.before', 'llm.after')
    assert after['call_id'] == before['call_id']
    assert after['payload']['usage']['input_tokens'] == 10
    assert after['payload']['usage']['output_tokens'] == 4


def test_decorated_async_failure_is_recorded_as_llm_error():
    s, client = traced_client()

    async def run():
        await client.messages.create(model='claude', max_tokens=5, messages=[], fail=True)

    with pytest.raises(RateLimitError):
        asyncio.run(run())
    assert [e['kind'] for e in llm_events(s)] == ['llm.before', 'llm.error']
    assert llm_events(s)[1]['error']['type'] == 'RateLimitError'


def test_decorated_async_stream_can_be_awaited_and_iterated():
    s, client = traced_client()

    async def run():
        stream = await client.messages.create(model='claude', max_tokens=5, messages=[], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(run())
    assert len(chunks) == 3
    kinds = [e['kind'] for e in llm_events(s)]
    assert kinds == ['llm.before', 'llm.after']
    assert llm_events(s)[1]['payload']['stream'] is True


def test_wrapped_method_still_looks_async():
    _, client = traced_client()
    assert inspect.iscoroutinefunction(client.messages.create)


def test_autoinstrument_patches_the_decorated_class_method():
    tracer = Tracer()
    s = tracer.create()
    module = types.ModuleType('anthropic.resources.messages')
    module.Messages, module.AsyncMessages = type('Messages', (), {}), AsyncMessages
    original = AsyncMessages.__dict__['create']

    def importer(name):
        if name == 'anthropic.resources.messages':
            return module
        raise ImportError(name)

    try:
        patched = autoinstrument(session=s, tracer=tracer, importer=importer)
        assert 'anthropic.resources.messages.AsyncMessages.create' in patched

        async def run():
            return await AsyncMessages().create(model='claude', max_tokens=5, messages=[])

        asyncio.run(run())
    finally:
        unpatch_all()
    assert AsyncMessages.__dict__['create'] is original
    assert [e['kind'] for e in llm_events(s)] == ['llm.before', 'llm.after']
    assert llm_events(s)[1]['payload']['usage']['input_tokens'] == 10


def test_awaitable_from_an_opaque_sync_callable_is_recorded_on_await():
    """A wrapper that hides the coroutine function entirely (no __wrapped__) still records on await."""
    inner = AsyncMessages()
    tracer = Tracer()
    s = tracer.create()
    wrapped = _wrap(lambda **kwargs: inner.create(**kwargs),
                    _Recorder(TracerSink(s, tracer), 'anthropic', 'messages', False))

    async def run():
        return await wrapped(model='claude', max_tokens=5, messages=[])

    assert asyncio.run(run()).id == 'msg_1'
    assert [e['kind'] for e in llm_events(s)] == ['llm.before', 'llm.after']
    assert llm_events(s)[1]['payload']['usage']['output_tokens'] == 4
