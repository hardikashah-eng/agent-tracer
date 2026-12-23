"""Streamed calls are summed up the way the provider means them (fake SDK shapes, no network).

- Anthropic: message_delta usage is cumulative and may carry input and cache counts as well as
  output_tokens; a count it carries replaces the one from message_start.
- OpenAI chat with n>1: the choices arrive interleaved; the first choice is reported, as for a
  non-streamed call, instead of a mix of all of them.
- OpenAI-compatible servers that repeat a tool call's name in every delta record one call per
  tool-call index, not one per delta.
"""
from types import SimpleNamespace as NS

from backend.advisor.model import build_trace
from backend.instrument import instrument
from backend.tracer import Tracer


class Stream:
    def __init__(self, chunks):
        self.chunks = chunks

    def create(self, **kwargs):
        return iter(self.chunks)


def run(chunks, anthropic=False, capture=True):
    tracer = Tracer()
    s = tracer.create()
    if anthropic:
        client = instrument(NS(messages=Stream(chunks)), session=s, tracer=tracer, capture_content=capture)
        list(client.messages.create(model='claude', messages=[], stream=True))
    else:
        client = instrument(NS(chat=NS(completions=Stream(chunks))), session=s, tracer=tracer, capture_content=capture)
        list(client.chat.completions.create(model='gpt-4o', messages=[], stream=True))
    after = [e for e in s.events if e['kind'] == 'llm.after'][-1]
    return after['payload'], s


# ---- Anthropic: cumulative message_delta usage ----

def test_anthropic_message_delta_input_and_cache_counts_replace_message_start():
    chunks = [NS(type='message_start', message=NS(model='claude-sonnet', usage=NS(input_tokens=10, output_tokens=1))),
              NS(type='content_block_start', content_block=NS(type='server_tool_use', name='web_search')),
              NS(type='message_delta', delta=NS(stop_reason='end_turn'),
                 usage=NS(input_tokens=2400, cache_read_input_tokens=900, cache_creation_input_tokens=100, output_tokens=55)),
              NS(type='message_stop')]
    payload, s = run(chunks, anthropic=True)
    assert payload['usage'] == {'input_tokens': 3400, 'cached_tokens': 900, 'cache_read_input_tokens': 900,
                                'cache_creation_input_tokens': 100, 'uncached_input_tokens': 2400,
                                'output_tokens': 55, 'total_tokens': 3455}
    llm = build_trace(s.id, s.events).llm_calls
    assert [(c.input_tokens, c.output_tokens) for c in llm] == [(3400, 55)]


def test_anthropic_usage_only_on_message_delta_is_kept():
    chunks = [NS(type='message_start', message=NS(model='claude-sonnet', usage=None)),
              NS(type='message_delta', delta=NS(stop_reason='end_turn'),
                 usage=NS(input_tokens=30, cache_read_input_tokens=70, cache_creation_input_tokens=None, output_tokens=8)),
              NS(type='message_stop')]
    payload, _ = run(chunks, anthropic=True)
    assert payload['usage']['input_tokens'] == 100 and payload['usage']['cached_tokens'] == 70
    assert payload['usage']['output_tokens'] == 8 and payload['usage']['total_tokens'] == 108


def test_anthropic_output_only_delta_keeps_message_start_input_and_cache():
    chunks = [NS(type='message_start', message=NS(model='claude-sonnet', usage=NS(input_tokens=5, cache_read_input_tokens=20,
                                                                               cache_creation_input_tokens=3, output_tokens=1))),
              NS(type='message_delta', delta=NS(stop_reason='end_turn'), usage=NS(output_tokens=12)),
              NS(type='message_stop')]
    payload, _ = run(chunks, anthropic=True)
    assert payload['usage'] == {'input_tokens': 28, 'cached_tokens': 20, 'cache_read_input_tokens': 20,
                                'cache_creation_input_tokens': 3, 'uncached_input_tokens': 5,
                                'output_tokens': 12, 'total_tokens': 40}


# ---- OpenAI chat: n>1 choices ----

def chunk(index, content=None, finish=None, tool_calls=None):
    return NS(model='gpt-4o', choices=[NS(index=index, delta=NS(content=content, tool_calls=tool_calls), finish_reason=finish)],
              usage=None)


def test_openai_n2_stream_reports_the_first_choice_only():
    chunks = [chunk(0, 'Hel'), chunk(1, 'Bon'), chunk(0, 'lo'), chunk(1, 'jour, mon ami'),
              chunk(0, finish='stop'), chunk(1, finish='length'),
              NS(model='gpt-4o', choices=[], usage=NS(prompt_tokens=9, completion_tokens=12, total_tokens=21))]
    payload, _ = run(chunks)
    assert payload['text'] == 'Hello', 'choices must not be interleaved into one text'
    assert payload['finish_reason'] == 'stop', 'finish_reason comes from the reported choice, not the last one seen'
    assert payload['usage'] == {'input_tokens': 9, 'output_tokens': 12, 'total_tokens': 21}


def test_openai_n2_tool_calls_come_from_the_first_choice():
    def call(i, name):
        return [NS(index=i, id=f'call_{i}', function=NS(name=name, arguments=''))]
    chunks = [chunk(1, tool_calls=call(0, 'other')), chunk(0, tool_calls=call(0, 'search')),
              chunk(1, finish='tool_calls'), chunk(0, finish='tool_calls')]
    payload, _ = run(chunks, capture=False)
    assert payload['tool_calls'] == ['search'] and payload['finish_reason'] == 'tool_calls'


# ---- OpenAI chat: tool-call deltas grouped by index ----

def tool_delta(index, name=None, args='', call_id=None):
    return chunk(0, tool_calls=[NS(index=index, id=call_id, function=NS(name=name, arguments=args))])


def test_name_repeated_in_every_delta_is_one_call():
    chunks = [tool_delta(0, 'get_weather', '', 'call_a'), tool_delta(0, 'get_weather', '{"city":'),
              tool_delta(0, 'get_weather', '"Paris"}'),
              tool_delta(1, 'get_time', '', 'call_b'), tool_delta(1, 'get_time', '{}'),
              chunk(0, finish='tool_calls')]
    payload, _ = run(chunks, capture=False)
    assert payload['tool_calls'] == ['get_weather', 'get_time']


def test_standard_openai_tool_deltas_unchanged():
    chunks = [tool_delta(0, 'get_weather', '', 'call_a'), tool_delta(0, None, '{"city":"Paris"}'),
              tool_delta(1, 'get_time', '', 'call_b'), tool_delta(1, None, '{}'),
              chunk(0, finish='tool_calls')]
    payload, _ = run(chunks, capture=False)
    assert payload['tool_calls'] == ['get_weather', 'get_time'] and payload['finish_reason'] == 'tool_calls'


def test_tool_deltas_without_index_or_id_stay_separate_calls():
    chunks = [chunk(0, tool_calls=[NS(function=NS(name='a'))]), chunk(0, tool_calls=[NS(function=NS(name='b'))])]
    payload, _ = run(chunks, capture=False)
    assert payload['tool_calls'] == ['a', 'b']
