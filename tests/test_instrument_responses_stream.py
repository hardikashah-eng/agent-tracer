"""Streamed OpenAI Responses API calls keep their usage when the response ends truncated or failed.

A Responses stream ends with one of response.completed, response.incomplete (for example when
max_output_tokens is hit) or response.failed; each carries the final response with its usage.
"""
from types import SimpleNamespace as NS

from backend.advisor.model import build_trace, is_failure
from backend.instrument import instrument
from backend.tracer import Tracer


def final_response(status, **extra):
    return NS(id='resp_9', model='gpt-5', status=status,
              output=[NS(type='message', content=[NS(type='output_text', text='Partial answer')])],
              usage=NS(input_tokens=500, output_tokens=64, total_tokens=564,
                       input_tokens_details=NS(cached_tokens=100), output_tokens_details=NS(reasoning_tokens=40)),
              **extra)


def events(terminal):
    return [NS(type='response.created', response=NS(id='resp_9', model='gpt-5', status='in_progress', output=[], usage=None)),
            NS(type='response.output_text.delta', delta='Partial answer'),
            terminal]


class Responses:
    def __init__(self, stream=None, result=None):
        self.stream, self.result = stream, result

    def create(self, **kwargs):
        return iter(self.stream) if kwargs.get('stream') else self.result


def traced(responses):
    tracer = Tracer()
    s = tracer.create()
    client = instrument(NS(responses=responses), session=s, tracer=tracer)
    return client, s


def stream(client):
    return client.responses.create(model='gpt-5', input='hi', stream=True)


def after_event(s):
    return [e for e in s.events if e['kind'] == 'llm.after'][-1]


USAGE = {'input_tokens': 500, 'output_tokens': 64, 'total_tokens': 564, 'cached_tokens': 100,
         'cache_read_input_tokens': 100, 'reasoning_tokens': 40}


def test_incomplete_stream_keeps_usage_model_and_reason():
    terminal = NS(type='response.incomplete', response=final_response('incomplete', incomplete_details=NS(reason='max_output_tokens')))
    client, s = traced(Responses(stream=events(terminal)))
    list(stream(client))
    payload = after_event(s)['payload']
    assert payload['usage'] == USAGE, 'tokens spent on a truncated response must still be counted'
    assert payload['response_model'] == 'gpt-5' and payload['response_id'] == 'resp_9'
    assert payload['finish_reason'] == 'incomplete' and payload['incomplete_reason'] == 'max_output_tokens'
    assert payload['stream'] is True and payload['stream_complete'] is True and payload['stream_chunks'] == 3
    llm = build_trace(s.id, s.events).llm_calls
    assert [(c.input_tokens, c.output_tokens) for c in llm] == [(500, 64)], 'the advisor counts the truncated call'


def test_failed_stream_keeps_usage_and_is_a_failure():
    terminal = NS(type='response.failed', response=final_response('failed', error=NS(code='server_error', message='The model crashed')))
    client, s = traced(Responses(stream=events(terminal)))
    list(stream(client))
    payload = after_event(s)['payload']
    assert payload['usage'] == USAGE
    assert payload['finish_reason'] == 'failed' and payload['success'] is False and payload['error'] == 'The model crashed'
    assert is_failure('llm.after', payload), 'a failed response reads as a failed call'


def test_failed_non_streamed_response_is_a_failure():
    client, s = traced(Responses(result=final_response('failed', error=NS(code='server_error', message='The model crashed'))))
    client.responses.create(model='gpt-5', input='hi')
    payload = after_event(s)['payload']
    assert payload['success'] is False and payload['error'] == 'The model crashed'


def test_stream_stopped_before_the_end_still_names_the_model():
    client, s = traced(Responses(stream=events(None)[:2]))
    proxy = stream(client)
    next(proxy)
    proxy.close()
    payload = after_event(s)['payload']
    assert payload['response_model'] == 'gpt-5' and payload['stream_complete'] is False


def test_completed_stream_unchanged():
    client, s = traced(Responses(stream=events(NS(type='response.completed', response=final_response('completed')))))
    list(stream(client))
    payload = after_event(s)['payload']
    assert payload['usage'] == USAGE and payload['finish_reason'] == 'completed'
    assert 'success' not in payload and 'incomplete_reason' not in payload
