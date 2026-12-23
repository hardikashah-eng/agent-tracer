"""A traced stream that the caller stops reading part-way still records its llm.after.

On main, `_StreamProxy.__iter__`/`__aiter__` returned the proxy itself, so a plain
`for chunk in stream: break` (no `with`, no close()) never reached StopIteration, close()
or __exit__: the call kept its llm.before and never got an llm.after, so it showed as
pending for the rest of the session. Fake SDK objects only; no network, no FastAPI.
"""
import asyncio
from types import SimpleNamespace as NS

import pytest

from backend.instrument import instrument
from backend.tracer import Tracer


def chunk(text, finish=None, usage=None):
    return NS(choices=[NS(delta=NS(content=text, tool_calls=None), finish_reason=finish)], usage=usage, model='gpt-4o')


def chunks():
    return [chunk('a'), chunk('b'), chunk('c', 'stop', NS(prompt_tokens=7, completion_tokens=3, total_tokens=10))]


class Completions:
    def create(self, **kwargs):
        return iter(chunks())


class AsyncIter:
    def __init__(self, items):
        self.items = list(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.items:
            raise StopAsyncIteration
        return self.items.pop(0)


class AsyncCompletions:
    async def create(self, **kwargs):
        return AsyncIter(chunks())


def traced(completions):
    tracer = Tracer()
    s = tracer.create()
    client = instrument(NS(chat=NS(completions=completions)), session=s, tracer=tracer)
    return s, client


def llm(s):
    return [e for e in s.events if e['kind'].startswith('llm.')]


def assert_one_incomplete_after(s, seen):
    events = llm(s)
    assert [e['kind'] for e in events] == ['llm.before', 'llm.after']
    before, after = events
    assert after['call_id'] == before['call_id']
    assert after['payload']['stream_complete'] is False
    assert after['payload']['stream_chunks'] == seen


def test_break_out_of_for_loop_records_llm_after():
    s, client = traced(Completions())
    stream = client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
    for _ in stream:
        break
    assert_one_incomplete_after(s, 1)


def test_return_from_inside_the_loop_records_llm_after():
    s, client = traced(Completions())

    def first_two():
        got = []
        for c in client.chat.completions.create(model='gpt-4o', messages=[], stream=True):
            got.append(c)
            if len(got) == 2:
                return got

    assert len(first_two()) == 2
    assert_one_incomplete_after(s, 2)


def test_exception_in_loop_body_records_llm_after_not_llm_error():
    s, client = traced(Completions())
    stream = client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
    with pytest.raises(KeyError):
        for _ in stream:
            raise KeyError('caller bug, not a model failure')
    assert_one_incomplete_after(s, 1)


def test_break_then_close_or_with_exit_records_once():
    s, client = traced(Completions())
    with client.chat.completions.create(model='gpt-4o', messages=[], stream=True) as stream:
        for _ in stream:
            break
    stream.close()
    assert_one_incomplete_after(s, 1)


def test_exhausted_stream_still_records_once_as_complete():
    s, client = traced(Completions())
    stream = client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
    assert len(list(stream)) == 3
    assert list(stream) == []
    events = llm(s)
    assert [e['kind'] for e in events] == ['llm.before', 'llm.after']
    assert events[1]['payload']['stream_complete'] is True
    assert events[1]['payload']['stream_chunks'] == 3


def test_manual_next_is_unchanged():
    s, client = traced(Completions())
    stream = client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
    assert next(stream).choices[0].delta.content == 'a'
    assert [e['kind'] for e in llm(s)] == ['llm.before'], 'still open: the caller may read on'
    assert [c.choices[0].delta.content for c in stream] == ['b', 'c']
    assert llm(s)[-1]['payload']['stream_complete'] is True


def test_break_out_of_async_for_records_llm_after():
    s, client = traced(AsyncCompletions())

    async def run():
        stream = await client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
        async for _ in stream:
            break
        # asyncio closes the abandoned async generator on its next pass of the loop.
        for _ in range(3):
            await asyncio.sleep(0)
        return [e['kind'] for e in llm(s)]

    assert asyncio.run(run()) == ['llm.before', 'llm.after']
    assert_one_incomplete_after(s, 1)


def test_exhausted_async_stream_records_once_as_complete():
    s, client = traced(AsyncCompletions())

    async def run():
        stream = await client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
        return [c async for c in stream]

    assert len(asyncio.run(run())) == 3
    events = llm(s)
    assert [e['kind'] for e in events] == ['llm.before', 'llm.after']
    assert events[1]['payload']['stream_complete'] is True
