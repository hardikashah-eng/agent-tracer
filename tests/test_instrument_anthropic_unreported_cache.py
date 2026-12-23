"""Anthropic usage that does not report cache counts must not be recorded as "0 cache reads".

The Anthropic SDK types `cache_read_input_tokens` and `cache_creation_input_tokens` as optional, and
Anthropic-compatible gateways often leave them out or send null. The OpenAI branch already leaves an
unreported count absent; the Anthropic branch turned it into 0, so the OTLP export claimed
`gen_ai.usage.cache_read.input_tokens = 0` and the Harness Advisor read a reported 0% cache hit rate.
A count the provider did report, 0 included, must still come through unchanged.
"""
from types import SimpleNamespace as NS

import pytest

from backend.advisor.model import build_trace
from backend.instrument import instrument
from backend.instrument.extract import normalize_usage
from backend.otlp_export import session_to_otlp
from backend.tracer import Tracer


class Messages:
    """A fake Anthropic messages resource returning the usage it was given."""

    def __init__(self, usage, stream_usage=None):
        self.usage, self.stream_usage = usage, stream_usage

    def create(self, **kwargs):
        if kwargs.get('stream'):
            return iter([NS(type='message_start', message=NS(model='claude-x', usage=self.stream_usage)),
                         NS(type='message_delta', delta=NS(stop_reason='end_turn'), usage=NS(output_tokens=7)),
                         NS(type='message_stop')])
        return NS(id='msg_1', model='claude-x', stop_reason='end_turn', content=[NS(type='text', text='ok')],
                  usage=self.usage)


def _traced(usage, stream=False, stream_usage=None):
    tracer = Tracer()
    s = tracer.create()
    client = instrument(NS(messages=Messages(usage, stream_usage)), session=s, tracer=tracer)
    result = client.messages.create(model='claude-x', messages=[], stream=stream)
    if stream:
        list(result)
    (after,) = [e for e in s.events if e['kind'] == 'llm.after']
    return s, after['payload'].get('usage')


@pytest.mark.parametrize('usage', [
    {'input_tokens': 120, 'output_tokens': 30},
    {'input_tokens': 120, 'output_tokens': 30, 'cache_read_input_tokens': None, 'cache_creation_input_tokens': None},
    NS(input_tokens=120, output_tokens=30, cache_read_input_tokens=None, cache_creation_input_tokens=None),
])
def test_unreported_cache_counts_stay_absent(usage):
    assert normalize_usage('anthropic', usage) == {'input_tokens': 120, 'uncached_input_tokens': 120,
                                                   'output_tokens': 30, 'total_tokens': 150}


def test_reported_zero_cache_counts_are_kept():
    usage = {'input_tokens': 120, 'output_tokens': 30, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0}
    assert normalize_usage('anthropic', usage) == {
        'input_tokens': 120, 'cached_tokens': 0, 'cache_read_input_tokens': 0, 'cache_creation_input_tokens': 0,
        'uncached_input_tokens': 120, 'output_tokens': 30, 'total_tokens': 150}


def test_only_the_reported_cache_count_is_recorded():
    usage = {'input_tokens': 20, 'cache_read_input_tokens': 100, 'output_tokens': 5}
    assert normalize_usage('anthropic', usage) == {
        'input_tokens': 120, 'cached_tokens': 100, 'cache_read_input_tokens': 100,
        'uncached_input_tokens': 20, 'output_tokens': 5, 'total_tokens': 125}


def test_usage_with_no_counts_is_not_recorded_as_zero_tokens():
    assert normalize_usage('anthropic', {}) is None
    assert normalize_usage('anthropic', NS(input_tokens=None, output_tokens=None)) is None


def test_traced_call_without_cache_counts_reads_as_unknown_in_advisor_and_otlp():
    s, usage = _traced(NS(input_tokens=120, output_tokens=30, cache_read_input_tokens=None,
                          cache_creation_input_tokens=None))
    assert 'cache_read_input_tokens' not in usage and 'cached_tokens' not in usage
    (call,) = build_trace(s.id, s.events).llm_calls
    assert (call.input_tokens, call.output_tokens, call.cached_tokens) == (120, 30, None)
    doc = session_to_otlp({'id': s.id, 'status': 'completed', 'events': s.events})
    spans = [sp for rs in doc['resourceSpans'] for ss in rs['scopeSpans'] for sp in ss['spans']]
    keys = {a['key'] for sp in spans for a in sp['attributes']}
    assert 'gen_ai.usage.input_tokens' in keys
    assert 'gen_ai.usage.cache_read.input_tokens' not in keys


def test_traced_call_with_reported_cache_reads_still_exports_them():
    s, usage = _traced(NS(input_tokens=20, output_tokens=30, cache_read_input_tokens=0,
                          cache_creation_input_tokens=0))
    assert usage['cache_read_input_tokens'] == 0
    (call,) = build_trace(s.id, s.events).llm_calls
    assert call.cached_tokens == 0


def test_stream_without_cache_counts_reads_as_unknown():
    s, usage = _traced(None, stream=True, stream_usage=NS(input_tokens=50, output_tokens=1))
    assert usage == {'input_tokens': 50, 'uncached_input_tokens': 50, 'output_tokens': 7, 'total_tokens': 57}
    (call,) = build_trace(s.id, s.events).llm_calls
    assert call.cached_tokens is None
