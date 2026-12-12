"""Integration check against the real OpenAI and Anthropic SDKs, if installed (skipped otherwise).

HTTP is answered by an in-process httpx.MockTransport: no network, no credentials.
"""
import importlib
import json

import pytest

from backend.instrument import autoinstrument, instrument, unpatch_all
from backend.tracer import Tracer

def make_client(factory, body):
    """Build an SDK client on a mock transport; newer SDK releases use httpx2 instead of httpx."""
    for name in ('httpx', 'httpx2'):
        try:
            lib = importlib.import_module(name)
            transport = lib.MockTransport(lambda request, lib=lib: lib.Response(200, json=body))
            return factory(api_key='test-not-a-key', http_client=lib.Client(transport=transport))
        except (ImportError, TypeError):
            continue
    pytest.skip('no compatible HTTP client library for this SDK version')


CHAT = {'id': 'chatcmpl-1', 'object': 'chat.completion', 'created': 1, 'model': 'gpt-4o-mini',
        'choices': [{'index': 0, 'finish_reason': 'stop', 'message': {'role': 'assistant', 'content': 'hi'}}],
        'usage': {'prompt_tokens': 11, 'completion_tokens': 2, 'total_tokens': 13,
                  'prompt_tokens_details': {'cached_tokens': 4}}}
MESSAGE = {'id': 'msg_1', 'type': 'message', 'role': 'assistant', 'model': 'claude-sonnet-4-5',
           'content': [{'type': 'tool_use', 'id': 'toolu_1', 'name': 'read_file', 'input': {}}],
           'stop_reason': 'tool_use', 'stop_sequence': None,
           'usage': {'input_tokens': 3, 'output_tokens': 7, 'cache_read_input_tokens': 20, 'cache_creation_input_tokens': 0}}


def test_real_openai_client():
    openai = pytest.importorskip('openai')
    tracer = Tracer()
    s = tracer.create()
    client = make_client(openai.OpenAI, CHAT)
    instrument(client, session=s, tracer=tracer)
    assert client.chat.completions.create(model='gpt-4o-mini', messages=[{'role': 'user', 'content': 'x'}]).id == 'chatcmpl-1'
    after = s.events[-1]
    assert after['kind'] == 'llm.after' and after['payload']['usage']['cached_tokens'] == 4


def test_real_sdk_classes_are_patched():
    openai = pytest.importorskip('openai')
    anthropic = pytest.importorskip('anthropic')
    tracer = Tracer()
    s = tracer.create()
    try:
        patched = autoinstrument(session=s, tracer=tracer)
        assert 'openai.resources.chat.completions.Completions.create' in patched
        assert 'anthropic.resources.messages.Messages.create' in patched
        oa = make_client(openai.OpenAI, CHAT)
        an = make_client(anthropic.Anthropic, MESSAGE)
        oa.chat.completions.create(model='gpt-4o-mini', messages=[])
        an.messages.create(model='claude-sonnet-4-5', max_tokens=10, messages=[])
    finally:
        unpatch_all()
    afters = [e for e in s.events if e['kind'] == 'llm.after']
    assert [a['payload']['provider'] for a in afters] == ['openai', 'anthropic']
    assert afters[1]['payload']['tool_calls'] == ['read_file'] and afters[1]['payload']['usage']['input_tokens'] == 23
    assert 'test-not-a-key' not in json.dumps(s.events)
