"""An exception the caller raises inside `with stream:` is not the model call's error.

Stand-in SDK objects only (no openai/anthropic, no network, no FastAPI).
"""
import asyncio
from types import SimpleNamespace as NS

import pytest

from backend.instrument import instrument
from backend.tracer import Tracer


def chunk(text='a'):
    return NS(choices=[NS(delta=NS(content=text, tool_calls=None), finish_reason=None)])


class FakeStream:
    """A provider stream that is its own context manager, like the SDKs' Stream objects."""

    def __init__(self, items, fail_after=None):
        self.items, self.fail_after, self.sent, self.exited = list(items), fail_after, 0, None

    def __iter__(self):
        return self

    def __next__(self):
        if self.fail_after is not None and self.sent == self.fail_after:
            raise ConnectionError('provider dropped the stream')
        if not self.items:
            raise StopIteration
        self.sent += 1
        return self.items.pop(0)

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.exited = exc_info
        return False


class AsyncFakeStream(FakeStream):
    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return self.__next__()
        except StopIteration:
            raise StopAsyncIteration from None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc_info):
        self.exited = exc_info
        return False


class Completions:
    def __init__(self, stream):
        self.stream = stream

    def create(self, **kwargs):
        return self.stream


class AsyncCompletions(Completions):
    async def create(self, **kwargs):
        return self.stream


def traced(completions):
    tracer = Tracer()
    s = tracer.create()
    client = instrument(NS(chat=NS(completions=completions)), session=s, tracer=tracer)
    return client, s


def llm_events(s):
    return [e for e in s.events if e['kind'].startswith('llm.')]


def assert_left_early(s, chunks):
    kinds = [e['kind'] for e in llm_events(s)]
    assert kinds == ['llm.before', 'llm.after'], kinds
    after = llm_events(s)[1]['payload']
    assert after['stream_complete'] is False and after['stream_chunks'] == chunks


def test_caller_error_inside_with_for_loop_is_not_an_llm_error():
    stream = FakeStream([chunk(), chunk(), chunk()])
    client, s = traced(Completions(stream))
    with pytest.raises(ValueError, match='my parser broke'):
        with client.chat.completions.create(model='gpt-4o', messages=[], stream=True) as st:
            for _ in st:
                raise ValueError('my parser broke')
    assert_left_early(s, chunks=1)
    assert stream.exited[0] is ValueError, 'the SDK stream still sees the exception and closes'


def test_caller_error_before_reading_any_chunk():
    client, s = traced(Completions(FakeStream([chunk()])))
    with pytest.raises(KeyError):
        with client.chat.completions.create(model='gpt-4o', messages=[], stream=True):
            raise KeyError('config')
    assert_left_early(s, chunks=0)


def test_caller_error_inside_async_with():
    stream = AsyncFakeStream([chunk(), chunk()])
    client, s = traced(AsyncCompletions(stream))

    async def run():
        async with await client.chat.completions.create(model='gpt-4o', messages=[], stream=True) as st:
            async for _ in st:
                raise ValueError('my parser broke')

    with pytest.raises(ValueError):
        asyncio.run(run())
    assert_left_early(s, chunks=1)
    assert stream.exited[0] is ValueError


def test_provider_error_inside_with_is_still_one_llm_error():
    client, s = traced(Completions(FakeStream([chunk(), chunk()], fail_after=1)))
    with pytest.raises(ConnectionError):
        with client.chat.completions.create(model='gpt-4o', messages=[], stream=True) as st:
            for _ in st:
                pass
    kinds = [e['kind'] for e in llm_events(s)]
    assert kinds == ['llm.before', 'llm.error'], kinds
    assert llm_events(s)[1]['payload']['error_type'] == 'ConnectionError'
