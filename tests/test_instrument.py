"""OpenAI and Anthropic SDK calls are traced without changing agent code (fake SDKs, no network)."""
import asyncio
import json
import sys
import types
from types import SimpleNamespace as NS

import pytest

from backend.advisor.model import build_trace
from backend.instrument import autoinstrument, instrument, uninstrument, unpatch_all
from backend.instrument.__main__ import main as run_main
from backend.instrument.extract import normalize_usage
from backend.tracer import Tracer


# ---- fake SDK shapes (attribute objects, as the real SDKs return) ----

def chat_response(tool=None):
    message = NS(content='Hello there', tool_calls=[NS(function=NS(name=tool, arguments='{}'))] if tool else None)
    return NS(id='chatcmpl-1', model='gpt-4o-2024-08-06', choices=[NS(message=message, finish_reason='tool_calls' if tool else 'stop')],
              usage=NS(prompt_tokens=120, completion_tokens=30, total_tokens=150,
                       prompt_tokens_details=NS(cached_tokens=100), completion_tokens_details=NS(reasoning_tokens=8)))


class Completions:
    def __init__(self, result=None, error=None, chunks=None):
        self.result, self.error, self.chunks, self.calls = result, error, chunks, []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if self.error:
            raise self.error
        if kwargs.get('stream'):
            return iter(self.chunks)
        return self.result


class Responses:
    def create(self, **kwargs):
        return NS(id='resp_1', model='gpt-5', status='completed',
                  output=[NS(type='reasoning'), NS(type='function_call', name='get_weather'),
                          NS(type='message', content=[NS(type='output_text', text='Sunny')])],
                  usage=NS(input_tokens=50, output_tokens=20, total_tokens=70,
                           input_tokens_details=NS(cached_tokens=10), output_tokens_details=NS(reasoning_tokens=5)))


class Messages:
    def create(self, **kwargs):
        if kwargs.get('stream'):
            return iter(anthropic_stream())
        return NS(id='msg_1', model='claude-sonnet-4-5', stop_reason='tool_use',
                  content=[NS(type='text', text='Checking'), NS(type='tool_use', name='read_file', input={})],
                  usage=NS(input_tokens=10, cache_read_input_tokens=900, cache_creation_input_tokens=90, output_tokens=40))


class AsyncMessages:
    async def create(self, **kwargs):
        await asyncio.sleep(0)
        if kwargs.get('stream'):
            return AsyncIter(anthropic_stream())
        return Messages().create(**kwargs)


class AsyncIter:
    def __init__(self, items):
        self.items = list(items)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.items:
            raise StopAsyncIteration
        return self.items.pop(0)


def anthropic_stream():
    return [NS(type='message_start', message=NS(model='claude-haiku', usage=NS(input_tokens=5, cache_read_input_tokens=20, output_tokens=1))),
            NS(type='content_block_start', content_block=NS(type='tool_use', name='grep')),
            NS(type='content_block_delta', delta=NS(text='hi')),
            NS(type='message_delta', delta=NS(stop_reason='end_turn'), usage=NS(output_tokens=12)),
            NS(type='message_stop')]


def openai_client(**kw):
    return NS(chat=NS(completions=Completions(**kw)), responses=Responses())


def session():
    tracer = Tracer()
    return tracer, tracer.create()


def llm_events(s):
    return [e for e in s.events if e['kind'].startswith('llm.')]


# ---- client wrapping ----

def test_openai_chat_call_is_traced_without_content():
    tracer, s = session()
    client = instrument(openai_client(result=chat_response('search')), session=s, tracer=tracer)
    result = client.chat.completions.create(model='gpt-4o', messages=[{'role': 'user', 'content': 'secret prompt'}],
                                            tools=[{'type': 'function', 'function': {'name': 'search'}}], temperature=0.2)
    assert result.id == 'chatcmpl-1', 'the SDK result is returned unchanged'
    before, after = llm_events(s)
    assert before['kind'] == 'llm.before' and after['kind'] == 'llm.after'
    assert before['call_id'] == after['call_id'] and before['name'] == 'gpt-4o'
    assert before['payload'] == {'provider': 'openai', 'operation': 'chat.completions', 'stream': False,
                                 'request_model': 'gpt-4o', 'message_count': 1, 'tools': ['search'],
                                 'temperature': 0.2, 'call_id': before['call_id']}
    assert after['payload']['usage'] == {'input_tokens': 120, 'output_tokens': 30, 'total_tokens': 150,
                                         'cached_tokens': 100, 'cache_read_input_tokens': 100, 'reasoning_tokens': 8}
    assert after['payload']['tool_calls'] == ['search'] and after['payload']['finish_reason'] == 'tool_calls'
    assert after['payload']['response_model'] == 'gpt-4o-2024-08-06'
    assert 'secret prompt' not in json.dumps(s.events) and 'Hello there' not in json.dumps(s.events)


def test_capture_content_is_opt_in():
    tracer, s = session()
    client = instrument(openai_client(result=chat_response()), session=s, tracer=tracer, capture_content=True)
    client.chat.completions.create(model='m', messages=[{'role': 'user', 'content': 'question'}])
    before, after = llm_events(s)
    assert before['payload']['messages'] == [{'role': 'user', 'content': 'question'}]
    assert after['payload']['text'] == 'Hello there'


def test_openai_responses_api():
    tracer, s = session()
    client = instrument(openai_client(), session=s, tracer=tracer)
    client.responses.create(model='gpt-5', input='hi', tools=[{'type': 'function', 'name': 'get_weather'}])
    before, after = llm_events(s)
    assert before['payload']['operation'] == 'responses' and before['payload']['tools'] == ['get_weather']
    assert after['payload']['tool_calls'] == ['get_weather'] and after['payload']['finish_reason'] == 'completed'
    assert after['payload']['usage'] == {'input_tokens': 50, 'output_tokens': 20, 'total_tokens': 70,
                                         'cached_tokens': 10, 'cache_read_input_tokens': 10, 'reasoning_tokens': 5}


def test_anthropic_usage_counts_cache_as_part_of_input():
    tracer, s = session()
    client = instrument(NS(messages=Messages()), session=s, tracer=tracer)
    client.messages.create(model='claude-sonnet-4-5', max_tokens=1024, system='secret system', messages=[])
    after = llm_events(s)[1]
    assert after['payload']['usage'] == {'input_tokens': 1000, 'cached_tokens': 900, 'cache_read_input_tokens': 900,
                                         'cache_creation_input_tokens': 90,
                                         'uncached_input_tokens': 10, 'output_tokens': 40, 'total_tokens': 1040}
    assert after['payload']['tool_calls'] == ['read_file'] and after['payload']['finish_reason'] == 'tool_use'
    assert 'secret system' not in json.dumps(s.events)


def test_errors_are_recorded_and_reraised():
    class RateLimitError(Exception):
        status_code = 429
    tracer, s = session()
    client = instrument(openai_client(error=RateLimitError('slow down')), session=s, tracer=tracer)
    with pytest.raises(RateLimitError):
        client.chat.completions.create(model='m', messages=[])
    error = llm_events(s)[1]
    assert error['kind'] == 'llm.error' and error['error']['type'] == 'RateLimitError'
    assert error['payload']['status_code'] == 429 and error['payload']['retryable'] is True


def test_openai_stream_records_once_when_exhausted():
    chunks = [NS(model='gpt-4o', choices=[NS(delta=NS(content='He', tool_calls=None), finish_reason=None)], usage=None),
              NS(model='gpt-4o', choices=[NS(delta=NS(content=None, tool_calls=[NS(function=NS(name='lookup'))]), finish_reason='tool_calls')], usage=None),
              NS(model='gpt-4o', choices=[], usage=NS(prompt_tokens=7, completion_tokens=3, total_tokens=10))]
    tracer, s = session()
    client = instrument(openai_client(chunks=chunks), session=s, tracer=tracer)
    stream = client.chat.completions.create(model='gpt-4o', messages=[], stream=True)
    assert len(llm_events(s)) == 1, 'nothing recorded until the stream ends'
    assert list(stream) == chunks
    after = llm_events(s)[1]
    assert after['payload']['usage'] == {'input_tokens': 7, 'output_tokens': 3, 'total_tokens': 10}
    assert after['payload']['tool_calls'] == ['lookup'] and after['payload']['stream_complete'] is True
    assert after['payload']['stream_chunks'] == 3
    list(stream)
    assert len(llm_events(s)) == 2


def test_stream_closed_early_is_marked_incomplete():
    tracer, s = session()
    client = instrument(NS(messages=Messages()), session=s, tracer=tracer)
    with client.messages.create(model='claude', messages=[], stream=True) as stream:
        next(stream)
    after = llm_events(s)[1]
    assert after['payload']['stream_complete'] is False and after['payload']['stream_chunks'] == 1


def test_anthropic_stream_usage_and_tools():
    tracer, s = session()
    client = instrument(NS(messages=Messages()), session=s, tracer=tracer)
    list(client.messages.create(model='claude', messages=[], stream=True))
    after = llm_events(s)[1]
    assert after['payload']['usage']['input_tokens'] == 25 and after['payload']['usage']['output_tokens'] == 12
    assert after['payload']['tool_calls'] == ['grep'] and after['payload']['finish_reason'] == 'end_turn'
    assert after['payload']['response_model'] == 'claude-haiku'


def test_async_client_and_async_stream():
    tracer, s = session()
    client = instrument(NS(messages=AsyncMessages()), session=s, tracer=tracer)

    async def run():
        await client.messages.create(model='claude', messages=[])
        stream = await client.messages.create(model='claude', messages=[], stream=True)
        return [chunk async for chunk in stream]

    chunks = asyncio.run(run())
    assert len(chunks) == 5
    kinds = [e['kind'] for e in llm_events(s)]
    assert kinds == ['llm.before', 'llm.after', 'llm.before', 'llm.after']
    assert llm_events(s)[3]['payload']['stream'] is True


def test_recording_failure_never_breaks_the_call(caplog):
    class Broken:
        def emit(self, *a, **k):
            raise ConnectionError('server down')
    client = instrument(openai_client(result=chat_response()), telemetry=Broken())
    assert client.chat.completions.create(model='m', messages=[]).id == 'chatcmpl-1'
    assert 'could not record' in caplog.text


def test_telemetry_client_sink():
    sent = []
    telemetry = NS(emit=lambda kind, name, payload, call_id=None, parent_call_id=None: sent.append((kind, name, call_id)))
    instrument(NS(messages=Messages()), telemetry=telemetry).messages.create(model='claude', messages=[])
    assert [k for k, _, _ in sent] == ['llm.before', 'llm.after'] and sent[0][2] == sent[1][2]


def test_instrument_twice_and_uninstrument():
    tracer, s = session()
    client = openai_client(result=chat_response())
    original = client.chat.completions.create
    instrument(client, session=s, tracer=tracer)
    with pytest.raises(TypeError):
        instrument(client, session=s, tracer=tracer)
    uninstrument(client)
    assert client.chat.completions.create == original
    client.chat.completions.create(model='m', messages=[])
    assert s.events == []


def test_unknown_client_and_missing_sink():
    with pytest.raises(TypeError):
        instrument(NS(), session=session()[1])
    with pytest.raises(ValueError):
        instrument(NS(messages=Messages()))


def test_traced_calls_feed_the_harness_advisor():
    tracer, s = session()
    client = instrument(NS(messages=Messages()), session=s, tracer=tracer)
    client.messages.create(model='claude-sonnet-4-5', messages=[])
    (call,) = build_trace(s.id, s.events).llm_calls
    assert (call.input_tokens, call.output_tokens, call.cached_tokens) == (1000, 40, 900)


@pytest.mark.parametrize('usage,expected', [
    (None, None),
    ({'prompt_tokens': -1, 'completion_tokens': 'x'}, None),
    ({'input_tokens': 3, 'output_tokens': 4}, {'input_tokens': 3, 'output_tokens': 4}),
])
def test_openai_usage_edge_cases(usage, expected):
    assert normalize_usage('openai', usage) == expected


# ---- class-level patching and the runner ----

@pytest.fixture
def fake_sdk(monkeypatch):
    chat_mod = types.ModuleType('openai.resources.chat.completions')
    chat_mod.Completions = type('Completions', (), {'create': lambda self, **kw: chat_response()})
    anth_mod = types.ModuleType('anthropic.resources.messages')
    anth_mod.Messages = type('Messages', (), {'create': Messages.create})
    anth_mod.AsyncMessages = type('AsyncMessages', (), {'create': AsyncMessages.create})
    modules = {'openai.resources.chat.completions': chat_mod, 'anthropic.resources.messages': anth_mod}
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    yield modules
    unpatch_all()


def test_autoinstrument_patches_installed_sdk_classes(fake_sdk):
    tracer, s = session()
    patched = autoinstrument(session=s, tracer=tracer, importer=lambda name: fake_sdk[name] if name in fake_sdk else (_ for _ in ()).throw(ImportError(name)))
    assert patched == ['openai.resources.chat.completions.Completions.create',
                       'anthropic.resources.messages.Messages.create', 'anthropic.resources.messages.AsyncMessages.create']
    fake_sdk['openai.resources.chat.completions'].Completions().create(model='gpt-4o', messages=[])
    fake_sdk['anthropic.resources.messages'].Messages().create(model='claude', messages=[])
    assert [e['name'] for e in llm_events(s)] == ['gpt-4o', 'gpt-4o', 'claude', 'claude']
    assert autoinstrument(session=s, tracer=tracer, importer=lambda n: fake_sdk.get(n) or (_ for _ in ()).throw(ImportError(n))) == []
    unpatch_all()
    fake_sdk['anthropic.resources.messages'].Messages().create(model='claude', messages=[])
    assert len(llm_events(s)) == 4


def test_autoinstrument_without_sdks_patches_nothing():
    def missing(name):
        raise ImportError(name)
    assert autoinstrument(session=session()[1], importer=missing) == []


class FakeTelemetry:
    def __init__(self):
        self.events, self.metadata = [], None

    def connect(self, metadata=None):
        self.metadata = metadata
        return 'sid'

    def emit(self, kind, name, payload=None, *, call_id=None, parent_call_id=None):
        self.events.append((kind, name, payload))


def test_runner_traces_an_unmodified_script(fake_sdk, tmp_path, monkeypatch):
    script = tmp_path / 'agent.py'
    script.write_text(
        'import sys\n'
        'from anthropic.resources.messages import Messages\n'
        'Messages().create(model="claude-x", messages=[{"role": "user", "content": sys.argv[1]}])\n')
    monkeypatch.setattr(sys, 'argv', list(sys.argv))
    telemetry = FakeTelemetry()
    assert run_main([str(script), 'hello'], client_factory=lambda: telemetry) == 0
    kinds = [k for k, _, _ in telemetry.events]
    assert kinds == ['agent.start', 'llm.before', 'llm.after', 'agent.completed']
    assert telemetry.metadata == {'source': 'autoinstrument', 'entrypoint': 'agent.py'}
    assert 'hello' not in json.dumps(telemetry.events)


def test_runner_reports_failures(fake_sdk, tmp_path, monkeypatch):
    monkeypatch.setattr(sys, 'argv', list(sys.argv))
    script = tmp_path / 'bad.py'
    script.write_text('raise RuntimeError("boom")\n')
    telemetry = FakeTelemetry()
    with pytest.raises(RuntimeError):
        run_main([str(script)], client_factory=lambda: telemetry)
    assert telemetry.events[-1][0] == 'agent.failed' and telemetry.events[-1][2]['error_type'] == 'RuntimeError'
    exit_script = tmp_path / 'exit.py'
    exit_script.write_text('raise SystemExit(3)\n')
    telemetry = FakeTelemetry()
    with pytest.raises(SystemExit):
        run_main([str(exit_script)], client_factory=lambda: telemetry)
    assert telemetry.events[-1][:2] == ('agent.failed', 'exit.py') and telemetry.events[-1][2] == {'exit_code': 3}


def test_runner_needs_token_and_a_target(monkeypatch):
    monkeypatch.delenv('AGENT_TRACER_INGEST_TOKEN', raising=False)
    with pytest.raises(SystemExit, match='AGENT_TRACER_INGEST_TOKEN'):
        run_main(['x.py'])
    with pytest.raises(SystemExit, match='script path or -m'):
        run_main([], client_factory=FakeTelemetry)


def test_runner_unreachable_server(monkeypatch):
    class Down(FakeTelemetry):
        def connect(self, metadata=None):
            raise OSError('connection refused')
    with pytest.raises(SystemExit, match='cannot reach'):
        run_main(['x.py'], client_factory=Down)
