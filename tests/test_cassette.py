"""Record and replay model and tool responses (TRC-17). Fake SDKs and tools; no network."""
import asyncio
import json
import os
import random
import socket
import subprocess
import sys
import textwrap
import time
import types
import uuid
from pathlib import Path

import pytest

from backend.cassette import (Cassette, NetworkBlocked, ReplayMiss, ReplayedError, call_tool, model_fingerprint,
                              patch_sdks, record, replay, span, tool, unpatch_sdks, wrap_client)
from backend.cassette.__main__ import main as cassette_main
from backend.tracer import Tracer

ROOT = Path(__file__).resolve().parent.parent


class Obj(dict):
    """A dict with attribute access, standing in for SDK response objects."""

    def __getattr__(self, key):
        try:
            return self[key]
        except KeyError:
            raise AttributeError(key) from None


def obj(value):
    if isinstance(value, dict):
        return Obj({k: obj(v) for k, v in value.items()})
    if isinstance(value, list):
        return [obj(v) for v in value]
    return value


def chat_response(content=None, tool_name=None, arguments=None):
    message = {'role': 'assistant', 'content': content}
    if tool_name:
        message['tool_calls'] = [{'id': f'call_{uuid.uuid4().hex[:8]}', 'type': 'function',
                                  'function': {'name': tool_name, 'arguments': json.dumps(arguments or {})}}]
    return obj({'id': f'chatcmpl-{uuid.uuid4().hex[:6]}', 'model': 'gpt-test',
                'choices': [{'index': 0, 'message': message, 'finish_reason': 'tool_calls' if tool_name else 'stop'}],
                'usage': {'prompt_tokens': 10, 'completion_tokens': 5, 'total_tokens': 15}})


class RandomModel:
    """A model that picks tools at random: every live run takes a different path."""

    def __init__(self, seed=None, steps=3):
        self.rng = random.Random(seed)
        self.steps = steps
        self.calls = 0

    def create(self, **kwargs):
        self.calls += 1
        done = sum(1 for m in kwargs['messages'] if m.get('role') == 'tool')
        if done >= self.steps:
            return chat_response(content='done')
        name = self.rng.choice(['search', 'read_file', 'run_tests'])
        return chat_response(tool_name=name, arguments={'arg': f'{name}-{self.rng.randint(0, 10_000)}'})


class ExplodingModel:
    def create(self, **kwargs):
        raise AssertionError('the live model must not be called during replay')


def client_for(model):
    client = types.SimpleNamespace(chat=types.SimpleNamespace(completions=model))
    return wrap_client(client)


@tool
def search(arg):
    return {'hits': [arg, time.time()]}  # different on every live call


@tool
def read_file(arg):
    return {'text': f'contents of {arg}', 'read_at': time.time()}


@tool(name='run_tests')
def run_tests_tool(arg):
    return {'passed': random.randint(0, 5), 'failed': random.randint(0, 2)}


TOOLS = {'search': search, 'read_file': read_file, 'run_tests': run_tests_tool}
TOOL_SPECS = [{'type': 'function', 'function': {'name': n, 'parameters': {'type': 'object'}}} for n in TOOLS]


def run_agent(client, task='fix the failing test', max_steps=10):
    messages = [{'role': 'system', 'content': 'You are a coding agent.'}, {'role': 'user', 'content': task}]
    sequence = []
    for _ in range(max_steps):
        reply = client.chat.completions.create(model='gpt-test', messages=messages, tools=TOOL_SPECS, temperature=0.7,
                                               timeout=30, user='someone')
        message = reply.choices[0].message
        if not message.get('tool_calls'):
            return sequence, message.content
        call = message.tool_calls[0]
        result = TOOLS[call.function.name](**json.loads(call.function.arguments))
        sequence.append(call.function.name)
        messages.append({'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': call.id, 'type': 'function', 'function': {'name': call.function.name,
                                                             'arguments': call.function.arguments}}]})
        messages.append({'role': 'tool', 'tool_call_id': call.id, 'content': json.dumps(result)})
    return sequence, None


def recorded_run(tmp_path, run_id='bad-run', seed=None, **kwargs):
    with record(run_id, directory=tmp_path, sdks=False, **kwargs) as rec:
        sequence, answer = run_agent(client_for(RandomModel(seed)))
    return rec, sequence, answer


# ---------------------------------------------------------------- determinism

def test_replay_gives_the_recorded_tool_sequence_every_time(tmp_path):
    rec, sequence, answer = recorded_run(tmp_path)
    assert rec.path == tmp_path / 'bad-run.json' and rec.path.is_file()
    cassette = Cassette.load(rec.path)
    assert cassette.tool_sequence() == sequence and len(sequence) == 3
    assert [e['type'] for e in cassette.entries] == ['model', 'tool'] * 3 + ['model']
    for _ in range(5):
        with replay('bad-run', directory=tmp_path, sdks=False) as run:
            replayed, replayed_answer = run_agent(client_for(ExplodingModel()))
        report = run.report()
        assert replayed == sequence and replayed_answer == answer == 'done'
        assert report['identical'] and report['same_tool_sequence']
        assert report['tool_sequence'] == sequence
        assert report['matched'] == {'exact': 7, 'position': 0} and report['misses'] == 0
        assert report['external_calls'] == 0 and report['unused_entries'] == 0


def test_tool_results_are_served_from_the_recording(tmp_path):
    with record('tools', directory=tmp_path, sdks=False):
        live = search(arg='x')
    with replay('tools', directory=tmp_path, sdks=False):
        assert search('x') == live  # a positional call binds to the same arguments
    assert Cassette.load(tmp_path / 'tools.json').entries[0]['request'] == {'name': 'search', 'arguments': {'arg': 'x'}}


def test_fingerprint_ignores_transport_settings_and_normalizes_content():
    base = {'model': 'm', 'messages': [{'role': 'user', 'content': 'hi'}], 'temperature': 0}
    same = {'model': 'm', 'messages': [{'role': 'user', 'content': [{'type': 'text', 'text': 'hi'}]}],
            'temperature': 0, 'timeout': 5, 'extra_headers': {'x': '1'}, 'user': 'u', 'metadata': {'a': 1}}
    assert model_fingerprint('openai', 'chat.completions', base) == model_fingerprint('openai', 'chat.completions', same)
    for changed in ({'temperature': 1}, {'model': 'n'}, {'messages': [{'role': 'user', 'content': 'hi!'}]},
                    {'tools': [{'name': 't'}]}, {'stream': True}):
        assert model_fingerprint('openai', 'chat.completions', {**base, **changed}) != \
            model_fingerprint('openai', 'chat.completions', base)
    assert model_fingerprint('openai', 'chat.completions', base).startswith('sha256:')


# ---------------------------------------------------------------- miss policies

def test_miss_policy_fail_raises_and_reports(tmp_path):
    recorded_run(tmp_path, seed=1)
    with replay('bad-run', directory=tmp_path, sdks=False) as run:
        run_agent(client_for(ExplodingModel()))
        with pytest.raises(ReplayMiss):
            search(arg='never recorded')
    report = run.report()
    assert report['misses'] == 1 and not report['identical']
    assert report['divergences'] == [{'kind': 'unrecorded_call', 'type': 'tool', 'name': 'search',
                                      'span_path': 'tool:search', 'position': report['divergences'][0]['position'],
                                      'policy': 'fail', 'request': report['divergences'][0]['request']}]


def test_miss_policy_stub_returns_empty_answers(tmp_path):
    recorded_run(tmp_path, seed=2)
    with replay('bad-run', directory=tmp_path, sdks=False, miss='stub') as run:
        client = client_for(ExplodingModel())
        run_agent(client)
        extra = client.chat.completions.create(model='gpt-other', messages=[{'role': 'user', 'content': 'more'}])
        assert extra.choices[0].message.content == '' and extra.choices[0].finish_reason == 'stop'
        assert search(arg='new') == {'replay_stub': True, 'tool': 'search'}
    report = run.report()
    assert report['misses'] == 2 and report['external_calls'] == 0


def test_miss_policy_passthrough_calls_live_and_counts_it(tmp_path):
    recorded_run(tmp_path, seed=3)
    live = RandomModel(seed=99, steps=0)
    with replay('bad-run', directory=tmp_path, sdks=False, miss='passthrough') as run:
        run_agent(client_for(ExplodingModel()))
        answer = client_for(live).chat.completions.create(model='gpt-other', messages=[{'role': 'user', 'content': 'x'}])
    assert answer.choices[0].message.content == 'done' and live.calls == 1
    assert run.report()['external_calls'] == 1


def test_unknown_miss_policy_is_rejected(tmp_path):
    recorded_run(tmp_path)
    with pytest.raises(ValueError):
        with replay('bad-run', directory=tmp_path, sdks=False, miss='retry'):
            pass


# ---------------------------------------------------------------- divergence report

def test_changed_prompt_matches_by_position_and_reports_the_difference(tmp_path):
    rec, sequence, _ = recorded_run(tmp_path, seed=4)
    with replay('bad-run', directory=tmp_path, sdks=False) as run:
        replayed, _ = run_agent(client_for(ExplodingModel()), task='fix the flaky test')
    report = run.report()
    assert replayed == sequence  # served by position, same responses
    assert report['matched']['position'] == 4 and report['matched']['exact'] == 3
    first = report['divergences'][0]
    assert first['kind'] == 'request_changed' and first['span_path'] == 'model:gpt-test' and first['position'] == 0
    assert {'path': 'messages[1].content', 'recorded': 'fix the failing test',
            'replayed': 'fix the flaky test'} in first['differences']


def test_agent_that_stops_early_leaves_unused_recordings(tmp_path):
    recorded_run(tmp_path, seed=5)
    with replay('bad-run', directory=tmp_path, sdks=False) as run:
        client = client_for(ExplodingModel())
        client.chat.completions.create(model='gpt-test', messages=[
            {'role': 'system', 'content': 'You are a coding agent.'},
            {'role': 'user', 'content': 'fix the failing test'}], tools=TOOL_SPECS, temperature=0.7)
    report = run.report()
    assert report['unused_entries'] == 6 and not report['same_tool_sequence']
    assert {d['kind'] for d in report['divergences']} == {'unused_recording'}


def test_report_is_written_and_traced(tmp_path):
    recorded_run(tmp_path, seed=6)
    tracer = Tracer(redaction='secrets')
    s = tracer.create()
    with replay('bad-run', directory=tmp_path, sdks=False, session=s, tracer=tracer,
                report_path=tmp_path / 'report.json'):
        run_agent(client_for(ExplodingModel()))
    assert json.loads((tmp_path / 'report.json').read_text())['identical'] is True
    kinds = [e['kind'] for e in s.events]
    assert kinds[-1] == 'cassette.report' and kinds.count('llm.after') == 4 and kinds.count('tool.after') == 3
    assert s.events[0]['payload']['cassette']['mode'] == 'replay'
    assert s.events[0]['payload']['cassette']['match'] == 'exact'


# ---------------------------------------------------------------- trace keys, spans, streams, errors

def test_entries_are_keyed_to_trace_spans(tmp_path):
    tracer = Tracer(redaction='secrets')
    s = tracer.create()
    with record(directory=tmp_path, sdks=False, session=s, tracer=tracer) as rec:
        run_agent(client_for(RandomModel(seed=7)))
    assert rec.cassette.run_id == s.id and rec.cassette.meta['trace_session_id'] == s.id
    starts = {e['call_id']: e for e in s.events if e['kind'] in ('llm.before', 'tool.before')}
    for entry in rec.cassette.entries:
        event = starts[entry['call_id']]
        assert event['payload']['cassette']['entry'] == entry['index']
        assert event['kind'].split('.')[0] == {'model': 'llm', 'tool': 'tool'}[entry['type']]


def test_nested_calls_inside_a_replayed_tool_are_covered(tmp_path):
    sub_model = client_for(RandomModel(seed=8, steps=0))

    @tool
    def research(topic):
        with span('subagent'):
            return sub_model.chat.completions.create(model='gpt-mini', messages=[{'role': 'user', 'content': topic}])\
                .choices[0].message.content

    with record('nested', directory=tmp_path, sdks=False) as rec:
        assert research(topic='x') == 'done'
    assert [(e['span_path'], e['parent']) for e in rec.cassette.entries] == [
        ('tool:research', None), ('tool:research/subagent/model:gpt-mini', 0)]
    assert rec.cassette.tool_sequence() == ['research']
    with replay('nested', directory=tmp_path, sdks=False) as run:
        assert research(topic='x') == 'done'
    assert run.report()['identical']


def stream_chunks():
    return [obj({'model': 'gpt-test', 'choices': [{'index': 0, 'delta': {'content': text}, 'finish_reason': None}]})
            for text in ('Hel', 'lo')] + [obj({'model': 'gpt-test', 'choices': [], 'usage': {
                'prompt_tokens': 3, 'completion_tokens': 2, 'total_tokens': 5}})]


class StreamingModel:
    def create(self, **kwargs):
        return iter(stream_chunks())


class AsyncModel:
    async def create(self, **kwargs):
        await asyncio.sleep(0)
        if kwargs.get('stream'):
            return AsyncChunks(stream_chunks())
        return chat_response(content='async answer')


class AsyncChunks:
    def __init__(self, chunks):
        self.chunks = list(chunks)

    def __aiter__(self):
        return self

    async def __anext__(self):
        if not self.chunks:
            raise StopAsyncIteration
        return self.chunks.pop(0)


def text_of(chunks):
    return ''.join(c.choices[0].delta.content for c in chunks if c.choices)


def test_streams_are_recorded_and_replayed(tmp_path):
    with record('stream', directory=tmp_path, sdks=False):
        live = text_of(list(client_for(StreamingModel()).chat.completions.create(model='m', messages=[], stream=True)))
    entry = Cassette.load(tmp_path / 'stream.json').entries[0]
    assert entry['stream'] is True and len(entry['chunks']) == 3
    with replay('stream', directory=tmp_path, sdks=False) as run:
        stream = client_for(ExplodingModel()).chat.completions.create(model='m', messages=[], stream=True)
        with stream:
            assert text_of(list(stream)) == live == 'Hello'
    assert run.report()['identical']


def test_async_models_streams_and_tools(tmp_path):
    @tool
    async def fetch(url):
        await asyncio.sleep(0)
        return {'url': url, 'at': time.time()}

    async def agent(client):
        answer = await client.chat.completions.create(model='m', messages=[{'role': 'user', 'content': 'q'}])
        chunks = [c async for c in await client.chat.completions.create(model='m', messages=[], stream=True)]
        return answer.choices[0].message.content, text_of(chunks), await fetch('https://example.invalid')

    with record('async', directory=tmp_path, sdks=False):
        live = asyncio.run(agent(client_for(AsyncModel())))

    class AsyncExploding:
        async def create(self, **kwargs):
            raise AssertionError('live call')

    with replay('async', directory=tmp_path, sdks=False) as run:
        assert asyncio.run(agent(client_for(AsyncExploding()))) == live
    assert run.report()['identical']


class RateLimited(Exception):
    status_code = 429


def test_recorded_failures_are_raised_again(tmp_path):
    class Failing:
        def __init__(self):
            self.n = 0

        def create(self, **kwargs):
            self.n += 1
            raise RateLimited('slow down') if self.n == 1 else TimeoutError('timed out')

    @tool
    def flaky(n):
        raise ValueError(f'bad input {n}')

    client = client_for(Failing())
    with record('errors', directory=tmp_path, sdks=False):
        for exc in (RateLimited, TimeoutError):
            with pytest.raises(exc):
                client.chat.completions.create(model='m', messages=[])
        with pytest.raises(ValueError):
            flaky(n=1)
    replay_client = client_for(ExplodingModel())
    with replay('errors', directory=tmp_path, sdks=False) as run:
        with pytest.raises(ReplayedError) as first:
            replay_client.chat.completions.create(model='m', messages=[])
        assert first.value.status_code == 429 and first.value.error_type == 'RateLimited'
        with pytest.raises(TimeoutError):
            replay_client.chat.completions.create(model='m', messages=[])
        with pytest.raises(ValueError, match='bad input 1'):
            flaky(n=1)
    assert run.report()['identical']


# ---------------------------------------------------------------- redaction and privacy

def test_stored_payloads_are_redacted_but_still_match(tmp_path):
    key = 'sk-ant-' + 'a1B2c3D4' * 4

    @tool
    def login(user, password):
        return {'token': 'ok', 'echo': f'Authorization: Bearer {"Z" * 24}', 'api_key': key}

    secret_prompt = [{'role': 'user', 'content': f'use key {key} please'}]
    with record('secret', directory=tmp_path, sdks=False, redaction='secrets'):
        client_for(RandomModel(seed=1, steps=0)).chat.completions.create(model='m', messages=secret_prompt)
        login(user='dev', password='hunter2-long-password')
    text = (tmp_path / 'secret.json').read_text()
    assert key not in text and 'hunter2-long-password' not in text and 'Z' * 24 not in text
    assert '[REDACTED:anthropic_key]' in text and '[REDACTED:field]' in text
    cassette = Cassette.load(tmp_path / 'secret.json')
    assert all(e['redacted'] > 0 for e in cassette.entries)
    assert oct((tmp_path / 'secret.json').stat().st_mode & 0o777) == '0o600'
    with replay('secret', directory=tmp_path, sdks=False) as run:  # fingerprints were taken before redaction
        client_for(ExplodingModel()).chat.completions.create(model='m', messages=secret_prompt)
        assert login(user='dev', password='hunter2-long-password')['api_key'] == '[REDACTED:field]'
    assert run.report()['matched']['exact'] == 2


def test_requests_can_be_kept_out_of_the_cassette(tmp_path):
    with record('private', directory=tmp_path, sdks=False, store_requests=False):
        run_agent(client_for(RandomModel(seed=9)), task='a confidential task description')
    text = (tmp_path / 'private.json').read_text()
    assert 'confidential task' not in text
    first = Cassette.load(tmp_path / 'private.json').entries[0]
    assert first['request'] == {'model': 'gpt-test', 'provider': 'openai', 'operation': 'chat.completions',
                                'message_count': 2, 'last_role': 'user',
                                'tools': ['search', 'read_file', 'run_tests']}
    with replay('private', directory=tmp_path, sdks=False) as run:
        run_agent(client_for(ExplodingModel()), task='another task')
    changed = [d for d in run.report()['divergences'] if d['kind'] == 'request_changed']
    assert changed and all('confidential' not in json.dumps(d) for d in changed)


# ---------------------------------------------------------------- network

def test_no_network_calls_during_replay(tmp_path, monkeypatch):
    recorded_run(tmp_path, seed=10)
    attempts = []

    def forbidden(self, address):
        attempts.append(address)
        raise AssertionError(f'network call to {address}')

    monkeypatch.setattr(socket.socket, 'connect', forbidden)
    monkeypatch.setattr(socket.socket, 'connect_ex', forbidden)
    monkeypatch.setattr(socket, 'getaddrinfo', lambda *a, **k: attempts.append(a) or [])
    for _ in range(3):
        with replay('bad-run', directory=tmp_path, sdks=False, network=True) as run:
            run_agent(client_for(ExplodingModel()))
        assert run.report()['identical']
    assert attempts == []


def test_offline_replay_blocks_remote_hosts_but_not_loopback(tmp_path):
    recorded_run(tmp_path, seed=11)
    originals = (socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo)
    server = socket.socket()
    server.bind(('127.0.0.1', 0))
    server.listen(1)
    try:
        with replay('bad-run', directory=tmp_path, sdks=False) as run:
            run_agent(client_for(ExplodingModel()))
            with pytest.raises(NetworkBlocked):
                socket.create_connection(('203.0.113.7', 443), timeout=1)
            with pytest.raises(NetworkBlocked):
                socket.getaddrinfo('api.openai.com', 443)
            socket.create_connection(server.getsockname(), timeout=1).close()
    finally:
        server.close()
    report = run.report()
    assert report['network_blocked'] == 2 and not report['identical']
    assert (socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo) == originals


# ---------------------------------------------------------------- integrations

def test_sdk_classes_are_patched_and_restored(tmp_path):
    module = types.ModuleType('openai.resources.chat.completions')
    model = RandomModel(seed=12, steps=0)
    module.Completions = type('Completions', (), {'create': lambda self, **kw: model.create(**kw)})
    original = module.Completions.__dict__['create']

    def importer(name):
        if name == 'openai.resources.chat.completions':
            return module
        raise ImportError(name)

    with record('sdk', directory=tmp_path, importer=importer):
        assert module.Completions.__dict__['create'] is not original
        live = module.Completions().create(model='m', messages=[{'role': 'user', 'content': 'hi'}])
    assert module.Completions.__dict__['create'] is original
    module.Completions.create = lambda self, **kw: (_ for _ in ()).throw(AssertionError('live'))
    with replay('sdk', directory=tmp_path, importer=importer) as run:
        assert module.Completions().create(model='m', messages=[{'role': 'user', 'content': 'hi'}]).choices[0]\
            .message.content == live.choices[0].message.content == 'done'
    assert run.report()['identical']
    assert patch_sdks(importer) == ['openai.resources.chat.completions.Completions.create']
    unpatch_sdks()


def test_telemetry_client_tools_go_through_the_cassette(tmp_path):
    from backend.external_client import TelemetryClient
    client = TelemetryClient('http://127.0.0.1:1', 'token')
    client.session_id = 'remote'
    sent = []
    client._post = lambda path, payload: sent.append(payload) or {}
    calls = []

    def live_tool(path):
        calls.append(path)
        return {'size': len(calls)}

    with record('telemetry', directory=tmp_path, sdks=False):
        assert client.tool('stat', {'path': '/tmp'}, live_tool) == {'size': 1}
    with replay('telemetry', directory=tmp_path, sdks=False):
        assert client.tool('stat', {'path': '/tmp'}, live_tool) == {'size': 1}
    assert calls == ['/tmp'] and [p['kind'] for p in sent] == ['tool.before', 'tool.after'] * 2


def test_tool_only_cassette_from_a_captured_trace(tmp_path):
    tracer = Tracer(redaction='secrets')
    s = tracer.create()
    for i, (name, args, result) in enumerate([('list_files', {'path': '.'}, ['a.py']),
                                              ('run_tests', {'command': 'pytest'}, {'failed': 1})]):
        tracer.emit(s, 'tool.before', name, {'arguments': args, 'call_id': f'c{i}'})
        tracer.emit(s, 'tool.after', name, {'result': result, 'call_id': f'c{i}'})
    path = Cassette.from_trace(s, 'from-trace').save(tmp_path / 'from-trace.json')
    with replay(path, sdks=False) as run:
        assert call_tool('list_files', lambda **_: 1 / 0, {'path': '.'}) == ['a.py']
        assert call_tool('run_tests', lambda **_: 1 / 0, {'command': 'pytest'}) == {'failed': 1}
    assert run.report()['identical'] and run.report()['tool_sequence'] == ['list_files', 'run_tests']


def test_cassette_files_are_validated(tmp_path):
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps({'kind': 'something-else'}))
    with pytest.raises(ValueError):
        Cassette.load(bad)
    with pytest.raises(ValueError):
        Cassette('../escape')
    with pytest.raises(FileNotFoundError):
        with replay('missing-run', directory=tmp_path, sdks=False):
            pass
    recorded_run(tmp_path)
    with pytest.raises(RuntimeError):
        with replay('bad-run', directory=tmp_path, sdks=False):
            with replay('bad-run', directory=tmp_path, sdks=False):
                pass


# ---------------------------------------------------------------- command line

FAKE_OPENAI = {
    'openai/__init__.py': '',
    'openai/resources/__init__.py': '',
    'openai/resources/chat/__init__.py': '',
    'openai/resources/chat/completions.py': '''
import json, os, random, time
class Completions:
    def create(self, **kwargs):
        with open(os.environ['LIVE_LOG'], 'a') as log:
            log.write('live\\n')
        done = sum(1 for m in kwargs['messages'] if m.get('role') == 'tool')
        if done >= 3:
            return {'choices': [{'message': {'role': 'assistant', 'content': 'done'}}]}
        name = random.choice(['search', 'read_file', 'run_tests'])
        return {'choices': [{'message': {'role': 'assistant', 'content': None, 'tool_calls': [
            {'id': 'call_%d' % random.randint(0, 10**9), 'type': 'function',
             'function': {'name': name, 'arguments': json.dumps({'arg': str(time.time())})}}]}}]}
''',
}

AGENT = '''
import json, sys, time
from openai.resources.chat.completions import Completions
try:
    from backend.cassette import tool
except ImportError:
    tool = lambda f: f

@tool
def run_tool(name, arg):
    return {'name': name, 'at': time.time()}

messages = [{'role': 'user', 'content': 'go'}]
sequence = []
while True:
    reply = Completions().create(model='gpt-test', messages=messages)
    message = reply['choices'][0]['message'] if isinstance(reply, dict) else reply.choices[0].message
    calls = message.get('tool_calls') if hasattr(message, 'get') else None
    if not calls:
        break
    call = calls[0]
    name = call['function']['name']
    result = run_tool(name, json.loads(call['function']['arguments'])['arg'])
    sequence.append(name)
    messages.append({'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': call['id'], 'type': 'function', 'function': {'name': name, 'arguments': call['function']['arguments']}}]})
    messages.append({'role': 'tool', 'tool_call_id': call['id'], 'content': json.dumps(result)})
with open(sys.argv[1], 'a') as out:
    out.write(json.dumps(sequence) + '\\n')
'''


@pytest.fixture
def agent_project(tmp_path, monkeypatch):
    sdk = tmp_path / 'sdk'
    for rel, text in FAKE_OPENAI.items():
        (sdk / rel).parent.mkdir(parents=True, exist_ok=True)
        (sdk / rel).write_text(textwrap.dedent(text))
    (tmp_path / 'agent.py').write_text(AGENT)
    monkeypatch.setenv('LIVE_LOG', str(tmp_path / 'live.log'))
    monkeypatch.setenv('AGENT_TRACER_CASSETTES', str(tmp_path / 'cassettes'))
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join([str(sdk), str(ROOT)]))
    return tmp_path


def sequences(project):
    return [json.loads(line) for line in (project / 'out.jsonl').read_text().splitlines()]


def test_cli_records_then_replays_offline(agent_project, capsys):
    command = ['--', sys.executable, str(agent_project / 'agent.py'), str(agent_project / 'out.jsonl')]
    assert cassette_main(['record', '--run-id', 'cli-run', *command]) == 0
    assert 'recorded 4 model and 3 tool calls' in capsys.readouterr().err
    assert (agent_project / 'live.log').read_text().count('live') == 4
    (agent_project / 'live.log').unlink()
    for _ in range(3):
        assert cassette_main(['replay', 'cli-run', '--fail-on-divergence', '--report',
                              str(agent_project / 'report.json'), *command]) == 0
        assert 'same tool sequence as the recording' in capsys.readouterr().err
    assert not (agent_project / 'live.log').exists()  # no live model call during replay
    runs = sequences(agent_project)
    assert len(runs) == 4 and all(run == runs[0] for run in runs) and len(runs[0]) == 3
    report = json.loads((agent_project / 'report.json').read_text())
    assert report['identical'] and report['matched']['exact'] == 7
    assert cassette_main(['cassette', 'show', 'cli-run']) == 0
    assert 'model:gpt-test#0' in capsys.readouterr().out


def test_cli_replay_exit_codes_and_backend_shadowing(agent_project, monkeypatch, capsys):
    command = ['--', sys.executable, str(agent_project / 'agent.py'), str(agent_project / 'out.jsonl')]
    assert cassette_main(['record', '--run-id', 'r', *command]) == 0
    # A different package named `backend` first on the path: the cassette still loads, under a private name,
    # and the SDK class is replayed. The agent's tools now run live, so their fresh results change the later
    # prompts: those model calls match by position, and the recorded tool calls go unused.
    shadow = agent_project / 'shadow'
    (shadow / 'backend').mkdir(parents=True)
    (shadow / 'backend' / '__init__.py').write_text('')
    monkeypatch.setenv('PYTHONPATH', os.pathsep.join([str(shadow), str(agent_project / 'sdk')]))
    assert cassette_main(['replay', 'r', '--miss', 'stub', '--fail-on-divergence', '--json', *command]) == 3
    report = json.loads(capsys.readouterr().out)
    assert report['matched'] == {'exact': 1, 'position': 3} and report['misses'] == 0
    assert report['unused_entries'] == 3 and report['same_tool_sequence'] is False
    assert {d['kind'] for d in report['divergences']} == {'request_changed', 'unused_recording'}
    assert (agent_project / 'live.log').read_text().count('live') == 4  # only the four recorded calls
    runs = sequences(agent_project)
    assert runs[1] == runs[0]  # still the recorded model decisions


def test_cli_refuses_to_replay_when_python_skips_site(agent_project, capsys):
    command = ['--', sys.executable, str(agent_project / 'agent.py'), str(agent_project / 'out.jsonl')]
    assert cassette_main(['record', '--run-id', 'r2', *command]) == 0
    capsys.readouterr()
    with pytest.raises(SystemExit, match='start-up hook'):
        cassette_main(['replay', 'r2', '--', sys.executable, '-S', '-c', 'pass'])
    code = cassette_main(['replay', 'r2', '--', 'sh', '-c', f'{sys.executable} -S -c pass'])
    assert code == 70 and 'did not start' in capsys.readouterr().err
    with pytest.raises(SystemExit):
        cassette_main(['replay', 'r2'])
    with pytest.raises(SystemExit):
        cassette_main(['record', '--run-id', 'r2', *command])  # exists without --force


def test_agent_tracer_command_dispatches(agent_project, capsys):
    from backend.cli import build_parser, main
    command = ['--', sys.executable, str(agent_project / 'agent.py'), str(agent_project / 'out.jsonl')]
    assert main(['record', '--run-id', 'r3', *command]) == 0
    assert main(['replay', 'r3', *command]) == 0
    help_text = build_parser().format_help()
    assert 'replay' in help_text and 'record' in help_text


def test_python_m_entry_point(agent_project):
    result = subprocess.run([sys.executable, '-m', 'backend.cassette', 'cassette', 'show', 'nothing-here'],
                            capture_output=True, text=True, cwd=ROOT)
    assert result.returncode != 0 and 'nothing-here' in result.stderr


def test_raw_response_requests_are_recorded_parsed_and_replayed_raw(tmp_path):
    class RawModel:
        def create(self, **kwargs):
            parsed = chat_response(content='raw answer')
            return types.SimpleNamespace(parse=lambda: parsed, headers={'x-request-id': 'abc'})

    raw = {'extra_headers': {'X-Stainless-Raw-Response': 'true'}}
    with record('raw', directory=tmp_path, sdks=False):
        live = client_for(RawModel()).chat.completions.create(model='m', messages=[], **raw)
    entry = Cassette.load(tmp_path / 'raw.json').entries[0]
    assert entry['raw'] is True and entry['response']['choices'][0]['message']['content'] == 'raw answer'
    with replay('raw', directory=tmp_path, sdks=False) as run:
        replayed = client_for(ExplodingModel()).chat.completions.create(model='m', messages=[], **raw)
    assert replayed.parse().choices[0].message.content == live.parse().choices[0].message.content
    assert run.report()['identical']


def test_cli_replay_refuses_a_second_python_process(agent_project, capfd):
    agent = f'{sys.executable} {agent_project / "agent.py"} {agent_project / "out.jsonl"}'
    assert cassette_main(['record', '--run-id', 'r4', '--', sys.executable, str(agent_project / 'agent.py'),
                          str(agent_project / 'out.jsonl')]) == 0
    code = cassette_main(['replay', 'r4', '--', 'sh', '-c', f'{agent} && {sys.executable} -c "print(1)"'])
    assert code == 70 and 'refusing to run this one live' in capfd.readouterr().err
