"""Request fingerprints for recorded model and tool calls.

A fingerprint is a SHA-256 over a canonical JSON form of the request, so the same request
gives the same key in every process and on every machine:

- model calls: provider, operation, model, the messages (or Responses `input`), `system` and
  `instructions`, the tools offered, and every other parameter except transport settings
  (timeouts, headers, `user`, `metadata` and the like, see VOLATILE_PARAMS);
- tool calls: the tool name and its arguments.

Canonical form: SDK objects become plain data (`model_dump`), keys are sorted, `None` values
and empty containers inside dicts are dropped, tuples become lists, line endings become `\\n`,
and a message whose content is a single text block is the same as the plain string. Values
that are neither JSON nor SDK models are reduced to their type name so a memory address never
leaks into a key. The hash is taken over the unredacted request and is one-way.
"""
import dataclasses
import hashlib
import json

FINGERPRINT_VERSION = 1

# Request keys that never change what the model answers, or that change on every call.
VOLATILE_PARAMS = frozenset({
    'timeout', 'extra_headers', 'extra_query', 'user', 'metadata', 'idempotency_key',
    'stream_options', 'store', 'service_tier', 'betas_header', 'safety_identifier', 'prompt_cache_key',
})
CONTENT_KEYS = ('messages', 'input', 'system', 'instructions')
MAX_DEPTH = 64


def plain(value, _depth=0):
    """A JSON-safe, unclipped copy of SDK objects, dataclasses and containers."""
    if _depth > MAX_DEPTH:
        return '<too-deep>'
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value if value == value and value not in (float('inf'), float('-inf')) else str(value)
    if isinstance(value, bytes):
        return f'<bytes:{len(value)}>'
    if isinstance(value, dict):
        return {str(k): plain(v, _depth + 1) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        items = sorted(value, key=repr) if isinstance(value, (set, frozenset)) else value
        return [plain(v, _depth + 1) for v in items]
    to_dict = getattr(value, 'to_dict', None)  # cassette Record
    if callable(to_dict) and getattr(value, '_agent_tracer_record', False):
        return plain(to_dict(), _depth + 1)
    dump = getattr(value, 'model_dump', None)
    if callable(dump):
        try:
            return plain(dump(mode='json'), _depth + 1)
        except TypeError:
            try:
                return plain(dump(), _depth + 1)
            except Exception:
                pass
        except Exception:
            pass
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return plain(dataclasses.asdict(value), _depth + 1)
    return f'<{type(value).__name__}>'


def _normalize(value, _depth=0):
    if _depth > MAX_DEPTH:
        return None
    if isinstance(value, str):
        return value.replace('\r\n', '\n')
    if isinstance(value, dict):
        out = {}
        for key in sorted(value):
            item = _normalize(value[key], _depth + 1)
            if item is None or item == [] or item == {}:
                continue
            out[key] = item
        return out
    if isinstance(value, list):
        return [_normalize(v, _depth + 1) for v in value]
    return value


def _normalize_message(message):
    if isinstance(message, dict):
        content = message.get('content')
        if (isinstance(content, list) and len(content) == 1 and isinstance(content[0], dict)
                and content[0].get('type') in ('text', 'input_text') and set(content[0]) <= {'type', 'text'}):
            message = dict(message, content=content[0].get('text'))
    return message


def canonical(value):
    """Canonical JSON text of any request-like value."""
    return json.dumps(_normalize(plain(value)), sort_keys=True, separators=(',', ':'), ensure_ascii=False)


def _digest(body):
    return 'sha256:' + hashlib.sha256(canonical(body).encode('utf-8')).hexdigest()


def normalize_model_request(provider, operation, kwargs):
    """The parts of a model request that decide the answer, as plain normalized data."""
    data = plain(dict(kwargs))
    request = {'provider': provider, 'operation': operation, 'model': data.get('model'),
               'stream': data.get('stream') is True}
    for key in CONTENT_KEYS:
        if key in data:
            value = data[key]
            if isinstance(value, list):
                value = [_normalize_message(m) for m in value]
            request[key] = value
    if 'tools' in data:
        request['tools'] = data['tools']
    request['params'] = {k: v for k, v in data.items()
                         if k not in VOLATILE_PARAMS and k not in CONTENT_KEYS and k not in ('model', 'tools', 'stream')}
    return _normalize(request)


def model_fingerprint(provider, operation, kwargs):
    return _digest({'v': FINGERPRINT_VERSION, 'kind': 'model',
                    **normalize_model_request(provider, operation, kwargs)})


def normalize_tool_request(name, arguments):
    return _normalize({'name': str(name), 'arguments': plain(arguments)})


def tool_fingerprint(name, arguments):
    return _digest({'v': FINGERPRINT_VERSION, 'kind': 'tool', **normalize_tool_request(name, arguments)})
