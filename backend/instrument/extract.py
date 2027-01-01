"""Provider-specific request/response fields for OpenAI and Anthropic SDK calls.

Works on SDK response objects (attribute access) and plain dicts alike, so no SDK import
is needed. Usage is reported in the aliases the flame chart and Harness Advisor read.
"""
PREVIEW = 2000

PROVIDERS = {
    'openai': {
        'client_paths': {'chat.completions': ('chat', 'completions'), 'responses': ('responses',)},
        'class_paths': {'chat.completions': ('openai.resources.chat.completions', ('Completions', 'AsyncCompletions')),
                        'responses': ('openai.resources.responses', ('Responses', 'AsyncResponses'))},
    },
    'anthropic': {
        'client_paths': {'messages': ('messages',)},
        'class_paths': {'messages': ('anthropic.resources.messages', ('Messages', 'AsyncMessages'))},
    },
}


def get(obj, key, default=None):
    if obj is None:
        return default
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def items(value):
    return list(value) if isinstance(value, (list, tuple)) else []


def _clip(text):
    if not isinstance(text, str):
        return None
    return text if len(text) <= PREVIEW else text[:PREVIEW] + f'... [{len(text) - PREVIEW} more chars]'


def _plain(value, depth=0):
    """A JSON-safe copy of SDK objects for optional content capture."""
    if depth > 6:
        return None
    if isinstance(value, (str, int, float, bool)) or value is None:
        return _clip(value) if isinstance(value, str) else value
    if isinstance(value, dict):
        return {str(k): _plain(v, depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v, depth + 1) for v in value[:200]]
    dump = getattr(value, 'model_dump', None)
    if callable(dump):
        try:
            return _plain(dump(), depth + 1)
        except Exception:
            return None
    return _clip(str(value))


def tool_names(tools):
    names = []
    for tool in items(tools):
        name = get(get(tool, 'function'), 'name') or get(tool, 'name') or get(tool, 'type')
        if name:
            names.append(str(name))
    return names


def before_payload(provider, operation, kwargs, capture):
    payload = {'provider': provider, 'operation': operation, 'stream': kwargs.get('stream') is True}
    if kwargs.get('model'):
        payload['request_model'] = str(kwargs['model'])
    messages = kwargs.get('messages', kwargs.get('input'))
    if isinstance(messages, (list, tuple)):
        payload['message_count'] = len(messages)
    if names := tool_names(kwargs.get('tools')):
        payload['tools'] = names
    for key in ('max_tokens', 'max_output_tokens', 'max_completion_tokens', 'temperature', 'tool_choice'):
        if isinstance(kwargs.get(key), (int, float, str)) and not isinstance(kwargs.get(key), bool):
            payload[key] = kwargs[key]
    if capture:
        payload['messages'] = _plain(messages)
        if kwargs.get('system') is not None:
            payload['system'] = _plain(kwargs['system'])
        if kwargs.get('instructions') is not None:
            payload['instructions'] = _plain(kwargs['instructions'])
    return payload


def _count(value):
    return value if type(value) is int and value >= 0 else None


def normalize_usage(provider, usage):
    """Return usage with cached and reasoning counts as subsets of input and output."""
    if usage is None:
        return None
    if provider == 'anthropic':
        fresh = _count(get(usage, 'input_tokens')) or 0
        read = _count(get(usage, 'cache_read_input_tokens')) or 0
        write = _count(get(usage, 'cache_creation_input_tokens')) or 0
        out = _count(get(usage, 'output_tokens'))
        result = {'input_tokens': fresh + read + write, 'cached_tokens': read, 'cache_read_input_tokens': read,
                  'cache_creation_input_tokens': write, 'uncached_input_tokens': fresh}
        if out is not None:
            result['output_tokens'] = out
            result['total_tokens'] = fresh + read + write + out
        return result
    inp = _count(get(usage, 'prompt_tokens', get(usage, 'input_tokens')))
    out = _count(get(usage, 'completion_tokens', get(usage, 'output_tokens')))
    details_in = get(usage, 'prompt_tokens_details') or get(usage, 'input_tokens_details')
    details_out = get(usage, 'completion_tokens_details') or get(usage, 'output_tokens_details')
    result = {}
    for key, value in (('input_tokens', inp), ('output_tokens', out), ('total_tokens', _count(get(usage, 'total_tokens'))),
                       ('cached_tokens', _count(get(details_in, 'cached_tokens'))),
                       ('reasoning_tokens', _count(get(details_out, 'reasoning_tokens')))):
        if value is not None:
            result[key] = value
    if 'cached_tokens' in result:  # the flame chart reads cached_tokens, the advisor cache_read_input_tokens
        result['cache_read_input_tokens'] = result['cached_tokens']
    return result or None


def _openai_chat(response, capture):
    out = {}
    choices = items(get(response, 'choices'))
    first = choices[0] if choices else None
    message = get(first, 'message')
    out['finish_reason'] = get(first, 'finish_reason')
    calls = [get(get(c, 'function'), 'name') for c in items(get(message, 'tool_calls'))]
    texts = [get(message, 'content')]
    return out, [c for c in calls if c], texts


def _openai_responses(response, capture):
    calls, texts = [], []
    for item in items(get(response, 'output')):
        kind = get(item, 'type')
        if kind in ('function_call', 'custom_tool_call'):
            calls.append(get(item, 'name'))
        elif kind == 'message':
            texts.extend(get(part, 'text') for part in items(get(item, 'content')))
        elif kind and kind.endswith('_call'):
            calls.append(kind)
    fields = {'finish_reason': get(response, 'status')}
    if get(response, 'status') == 'incomplete':
        fields['incomplete_reason'] = get(get(response, 'incomplete_details'), 'reason')
    elif get(response, 'status') == 'failed':  # the SDK returns a failed response instead of raising
        error = get(response, 'error')
        fields['success'] = False
        fields['error'] = _clip(str(get(error, 'message') or get(error, 'code') or 'response failed'))[:500]
    return fields, [c for c in calls if c], texts


def _anthropic(response, capture):
    calls, texts = [], []
    for block in items(get(response, 'content')):
        if get(block, 'type') in ('tool_use', 'server_tool_use'):
            calls.append(get(block, 'name'))
        elif get(block, 'type') == 'text':
            texts.append(get(block, 'text'))
    return {'finish_reason': get(response, 'stop_reason')}, [c for c in calls if c], texts


EXTRACTORS = {'chat.completions': _openai_chat, 'responses': _openai_responses, 'messages': _anthropic}


def after_payload(provider, operation, response, capture, state=None):
    if state is not None:
        return state.payload()
    fields, calls, texts = EXTRACTORS[operation](response, capture)
    payload = {'provider': provider, **{k: v for k, v in fields.items() if v is not None}}
    if get(response, 'model'):
        payload['response_model'] = str(get(response, 'model'))
    if get(response, 'id'):
        payload['response_id'] = str(get(response, 'id'))
    if usage := normalize_usage(provider, get(response, 'usage')):
        payload['usage'] = usage
    if calls:
        payload['tool_calls'] = [str(c) for c in calls]
    if capture:
        text = '\n'.join(t for t in texts if isinstance(t, str))
        if text:
            payload['text'] = _clip(text)
    return payload


# The statuses the OpenAI and Anthropic Python SDKs retry by themselves: request timeout, lock
# timeout, rate limit and server errors. Their ``x-should-retry`` response header overrides this.
SDK_RETRY_STATUSES = (408, 409, 429)


def _sdk_retries(exc, status):
    headers = get(get(exc, 'response'), 'headers')
    hint = headers.get('x-should-retry') if callable(getattr(headers, 'get', None)) else None
    if hint in ('true', 'false'):
        return hint == 'true'
    return status in SDK_RETRY_STATUSES or status >= 500


def error_payload(provider, exc):
    status = get(exc, 'status_code')
    payload = {'provider': provider, 'error_type': type(exc).__name__, 'error': _clip(str(exc))[:500] or type(exc).__name__,
               'success': False}
    if type(status) is int:
        payload['status_code'] = status
        payload['retryable'] = _sdk_retries(exc, status)
    elif type(exc).__name__ in ('APIConnectionError', 'APITimeoutError', 'TimeoutError', 'ConnectionError'):
        payload['retryable'] = True
    return payload


# A Responses stream ends with exactly one of these; each carries the final response with its usage.
RESPONSES_TERMINAL = ('response.completed', 'response.incomplete', 'response.failed')


class StreamState:
    """Accumulate what a streamed response reports, chunk by chunk."""

    def __init__(self, provider, capture):
        self.provider, self.capture = provider, capture
        self.usage, self.model, self.finish, self.calls, self.texts = None, None, None, [], []
        self.final = None
        self.complete = True
        self.chunks = 0

    def add(self, chunk):
        self.chunks += 1
        kind = get(chunk, 'type')
        if self.provider == 'anthropic':
            if kind == 'message_start':
                message = get(chunk, 'message')
                self.model = get(message, 'model') or self.model
                self.usage = normalize_usage('anthropic', get(message, 'usage'))
            elif kind == 'content_block_start' and get(get(chunk, 'content_block'), 'type') in ('tool_use', 'server_tool_use'):
                self.calls.append(get(get(chunk, 'content_block'), 'name'))
            elif kind == 'content_block_delta' and self.capture:
                self.texts.append(get(get(chunk, 'delta'), 'text'))
            elif kind == 'message_delta':
                self.finish = get(get(chunk, 'delta'), 'stop_reason') or self.finish
                out = _count(get(get(chunk, 'usage'), 'output_tokens'))
                if out is not None:
                    usage = self.usage or {'input_tokens': 0, 'cached_tokens': 0, 'cache_read_input_tokens': 0}
                    usage['output_tokens'] = out
                    usage['total_tokens'] = usage.get('input_tokens', 0) + out
                    self.usage = usage
            return
        if kind in RESPONSES_TERMINAL:  # OpenAI Responses API stream: the last event carries the whole response
            self.final = get(chunk, 'response')
            return
        if kind in ('response.created', 'response.in_progress'):  # keep the model if the stream stops early
            self.model = get(get(chunk, 'response'), 'model') or self.model
            return
        self.model = get(chunk, 'model') or self.model
        for choice in items(get(chunk, 'choices')):
            delta = get(choice, 'delta')
            self.finish = get(choice, 'finish_reason') or self.finish
            for call in items(get(delta, 'tool_calls')):
                name = get(get(call, 'function'), 'name')
                if name:
                    self.calls.append(name)
            if self.capture:
                self.texts.append(get(delta, 'content'))
        if get(chunk, 'usage') is not None:
            self.usage = normalize_usage('openai', get(chunk, 'usage'))

    def payload(self):
        if self.final is not None:
            payload = after_payload(self.provider, 'responses', self.final, self.capture)
        else:
            payload = {'provider': self.provider}
            if self.model:
                payload['response_model'] = str(self.model)
            if self.finish:
                payload['finish_reason'] = self.finish
            if self.usage:
                payload['usage'] = self.usage
            if calls := [str(c) for c in self.calls if c]:
                payload['tool_calls'] = calls
            if self.capture and (text := ''.join(t for t in self.texts if isinstance(t, str))):
                payload['text'] = _clip(text)
        payload.update(stream=True, stream_chunks=self.chunks, stream_complete=self.complete)
        return payload
