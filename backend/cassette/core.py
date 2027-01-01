"""Record model and tool responses into a cassette, and serve them back on replay.

Recording stores, for every model call, a request fingerprint (see fingerprint.py), the
normalized request, and the response (or its stream chunks, or its error); for every tool
call, the name and arguments and the result. Each entry carries its span path, its position
within that span path and, when a trace session is given, the call_id of the trace events
it produced. Stored payloads are redacted with the same rules as trace events
(backend/redact.py).

Replay serves recorded responses instead of calling the model or the tool. A request is
matched by exact fingerprint first, then by its sequence position within the same span path.
A request that matches neither is a miss, handled by the miss policy:

    fail         raise ReplayMiss (default; nothing live is ever called)
    passthrough  call the real model or tool and say so in the report
    stub         return an empty provider-shaped response (or your own stub)

The replay report lists every divergence: requests that changed, unrecorded calls, recorded
calls the replayed agent never made, and blocked network attempts.
"""
import builtins
import contextlib
import contextvars
import copy
import functools
import importlib
import inspect
import ipaddress
import json
import logging
import os
import re
import socket
import tempfile
import threading
import time
import uuid
from collections import Counter, defaultdict
from pathlib import Path

from ..redact import configured_mode, redact_value
from .fingerprint import (FINGERPRINT_VERSION, model_fingerprint, normalize_model_request,
                          normalize_tool_request, plain, tool_fingerprint)

log = logging.getLogger('agent_tracer.cassette')

SCHEMA_VERSION = 1
CASSETTE_KIND = 'agent-tracer.cassette'
MISS_POLICIES = ('fail', 'passthrough', 'stub')
TRUSTED_TYPE_ROOTS = ('openai', 'anthropic')
MARK = '_agent_tracer_cassette_original'
RUN_ID = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
CLIP = 300

_STACK = contextvars.ContextVar('agent_tracer_cassette_span', default=())
_ACTIVE = None
_ACTIVE_LOCK = threading.Lock()


class ReplayMiss(LookupError):
    """A replayed agent asked for a model or tool call that the cassette does not hold."""


class ReplayedError(Exception):
    """A recorded failure raised again on replay (the original exception type is not importable here)."""

    def __init__(self, error_type, message, status_code=None):
        super().__init__(f'{error_type}: {message}')
        self.error_type, self.status_code = error_type, status_code


class NetworkBlocked(ConnectionError):
    """A network connection attempted during an offline replay."""


# ---------------------------------------------------------------------------------------
# Plain data with attribute access, so agent code written for SDK objects keeps working.

class Record:
    """A recorded dict readable as `obj.key` and `obj['key']`; nested dicts become Records."""

    __slots__ = ('_data',)
    _agent_tracer_record = True

    def __init__(self, data):
        object.__setattr__(self, '_data', data)

    def __getattr__(self, key):
        data = object.__getattribute__(self, '_data')
        if key in data:
            return wrap(data[key])
        raise AttributeError(key)

    def __getitem__(self, key):
        return wrap(self._data[key])

    def get(self, key, default=None):
        return wrap(self._data[key]) if key in self._data else default

    def __contains__(self, key):
        return key in self._data

    def __iter__(self):
        return iter(self._data)

    def __len__(self):
        return len(self._data)

    def __eq__(self, other):
        other = other._data if isinstance(other, Record) else other
        return self._data == other

    __hash__ = None

    def __setattr__(self, key, value):
        raise AttributeError('recorded responses are read-only')

    def __repr__(self):
        return f'Record({self._data!r})'

    def keys(self):
        return self._data.keys()

    def to_dict(self):
        return copy.deepcopy(self._data)

    def model_dump(self, **_):
        return self.to_dict()

    def model_dump_json(self, **_):
        return json.dumps(self._data)


def wrap(value):
    if isinstance(value, dict):
        return Record(value)
    if isinstance(value, list):
        return [wrap(v) for v in value]
    return value


def type_name(obj):
    cls = type(obj)
    return f'{cls.__module__}.{cls.__qualname__}'


def revive(data, recorded_type=None):
    """Rebuild an SDK response object when the SDK is installed, else a Record."""
    data = copy.deepcopy(data)
    if recorded_type and isinstance(data, dict) and recorded_type.split('.', 1)[0] in TRUSTED_TYPE_ROOTS:
        module_name, _, class_name = recorded_type.rpartition('.')
        try:
            cls = getattr(importlib.import_module(module_name), class_name)
            return cls.model_validate(data)
        except Exception:
            pass
    return wrap(data)


def error_record(exc):
    status = getattr(exc, 'status_code', None)
    return {'type': type(exc).__name__, 'module': type(exc).__module__, 'message': str(exc)[:2000],
            'status_code': status if type(status) is int else None}


def raise_recorded(error):
    cls = getattr(builtins, error.get('type', ''), None) if error.get('module') == 'builtins' else None
    if isinstance(cls, type) and issubclass(cls, Exception):
        raise cls(error.get('message', ''))
    raise ReplayedError(error.get('type', 'Error'), error.get('message', ''), error.get('status_code'))


def default_stub(kind, name, request):
    """An empty, well-formed answer for a missed call under the `stub` policy."""
    if kind == 'tool':
        return {'replay_stub': True, 'tool': name}
    model, operation = request.get('model') or name, request.get('operation')
    if operation == 'messages':
        return {'id': 'replay-stub', 'type': 'message', 'role': 'assistant', 'model': model, 'content': [],
                'stop_reason': 'end_turn', 'usage': {'input_tokens': 0, 'output_tokens': 0}}
    if operation == 'responses':
        return {'id': 'replay-stub', 'object': 'response', 'model': model, 'status': 'completed', 'output': [],
                'usage': {'input_tokens': 0, 'output_tokens': 0, 'total_tokens': 0}}
    return {'id': 'replay-stub', 'object': 'chat.completion', 'model': model,
            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': ''}, 'finish_reason': 'stop'}],
            'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}}


# ---------------------------------------------------------------------------------------
# Cassette files

def cassette_dir(env=None):
    env = os.environ if env is None else env
    if env.get('AGENT_TRACER_CASSETTES'):
        return Path(env['AGENT_TRACER_CASSETTES']).expanduser()
    from ..cli import default_home
    return default_home(env) / 'cassettes'


def resolve(ref, directory=None):
    """A cassette path from a run ID (looked up in the cassette directory) or a file path."""
    ref = str(ref)
    path = Path(ref).expanduser()
    if ref.endswith('.json') or os.sep in ref or (os.altsep and os.altsep in ref):
        return path
    if not RUN_ID.match(ref):
        raise ValueError(f'not a run ID or a cassette path: {ref!r}')
    return Path(directory or cassette_dir()) / f'{ref}.json'


def new_run_id():
    return time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]


class Cassette:
    def __init__(self, run_id, entries=None, meta=None):
        if not RUN_ID.match(str(run_id)):
            raise ValueError(f'invalid run ID {run_id!r}: letters, digits, dot, dash and underscore only')
        self.run_id = str(run_id)
        self.entries = list(entries or [])
        self.meta = dict(meta or {})

    def to_dict(self):
        return {'schema_version': SCHEMA_VERSION, 'kind': CASSETTE_KIND, 'run_id': self.run_id,
                'fingerprint_version': FINGERPRINT_VERSION, **self.meta, 'entries': self.entries}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict) or data.get('kind') != CASSETTE_KIND:
            raise ValueError('not an agent-tracer cassette')
        if data.get('schema_version') != SCHEMA_VERSION:
            raise ValueError(f'unsupported cassette schema {data.get("schema_version")!r}')
        if data.get('fingerprint_version') != FINGERPRINT_VERSION:
            raise ValueError('cassette was recorded with another fingerprint version; record it again')
        meta = {k: v for k, v in data.items()
                if k not in ('schema_version', 'kind', 'run_id', 'fingerprint_version', 'entries')}
        entries = data.get('entries')
        if not isinstance(entries, list) or any(not isinstance(e, dict) or e.get('type') not in ('model', 'tool')
                                                for e in entries):
            raise ValueError('cassette entries must be model or tool records')
        return cls(data['run_id'], entries, meta)

    @classmethod
    def load(cls, path):
        return cls.from_dict(json.loads(Path(path).read_text(encoding='utf-8')))

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix='.cassette-', suffix='.json', dir=path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as handle:
                json.dump(self.to_dict(), handle, indent=1, sort_keys=False, allow_nan=False)
                handle.write('\n')
            os.chmod(tmp, 0o600)
            os.replace(tmp, path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise
        return path

    def tool_sequence(self):
        """Names of the tools the agent itself called (not tools nested inside a tool), in order."""
        return [e['name'] for e in self.entries if e['type'] == 'tool' and e.get('parent') is None]

    @classmethod
    def from_trace(cls, session, run_id=None):
        """Tool-only cassette from a captured trace (tool.before arguments + tool.after/error results)."""
        from ..replay import records
        entries, positions = [], Counter()
        for call in records(session.events):
            path = f'tool:{call["name"]}'
            response = call['response']
            entry = {'index': len(entries), 'type': 'tool', 'name': call['name'], 'span_path': path,
                     'position': positions[path], 'parent': None, 'call_id': call['call_id'],
                     'fingerprint': tool_fingerprint(call['name'], call['arguments']),
                     'request': normalize_tool_request(call['name'], call['arguments'])}
            positions[path] += 1
            if call['error']:
                entry['error'] = {'type': response.get('error_type', 'Error'), 'module': None,
                                  'message': str(response.get('error', 'Failure reported')), 'status_code': None}
            else:
                entry['result'] = response.get('result', response) if isinstance(response, dict) else response
            entries.append(entry)
        return cls(run_id or session.id, entries, {'created_at': time.time(), 'source': 'trace',
                                                   'trace_session_id': session.id, 'redaction': 'trace'})


# ---------------------------------------------------------------------------------------
# Span paths

@contextlib.contextmanager
def span(name):
    """Group the calls inside into a named span, so replay matches positions within it."""
    token = _STACK.set(_STACK.get() + ((str(name), None),))
    try:
        yield
    finally:
        _STACK.reset(token)


def _span_path(label):
    return '/'.join([part for part, _ in _STACK.get()] + [label])


def _parent():
    for _, index in reversed(_STACK.get()):
        if index is not None:
            return index
    return None


def _clip(value):
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    return text if len(text) <= CLIP else text[:CLIP] + f'... [{len(text) - CLIP} more chars]'


def request_diff(recorded, replayed, limit=8):
    """Where a replayed request differs from the recorded one: [{path, recorded, replayed}]."""
    out = []

    def walk(a, b, path):
        if len(out) >= limit:
            return
        if isinstance(a, dict) and isinstance(b, dict):
            for key in sorted(set(a) | set(b)):
                walk(a.get(key, '<absent>'), b.get(key, '<absent>'), f'{path}.{key}' if path else key)
        elif isinstance(a, list) and isinstance(b, list):
            for i in range(max(len(a), len(b))):
                walk(a[i] if i < len(a) else '<absent>', b[i] if i < len(b) else '<absent>', f'{path}[{i}]')
        elif a != b:
            out.append({'path': path or '.', 'recorded': _clip(a), 'replayed': _clip(b)})

    walk(recorded or {}, replayed or {}, '')
    return out


# ---------------------------------------------------------------------------------------
# Trace events (optional): the same llm.* shape as backend.instrument, plus tool.* events.

class _Events:
    def __init__(self, session, tracer, telemetry, capture_content):
        self.sink = None
        self.capture = capture_content
        if session is not None or telemetry is not None:
            from ..instrument import _sink
            self.sink = _sink(session, tracer, telemetry)
        self.warned = False

    def emit(self, kind, name, payload, call_id):
        if self.sink is None:
            return
        try:
            self.sink.emit(kind, name, payload, call_id)
        except Exception as exc:  # tracing never changes the agent's outcome
            if not self.warned:
                log.warning('agent-tracer could not record %s: %s', kind, exc)
                self.warned = True

    def model_before(self, provider, operation, kwargs, info):
        from ..instrument.extract import before_payload
        call_id = uuid.uuid4().hex
        try:
            payload = before_payload(provider, operation, kwargs, self.capture)
        except Exception:
            payload = {'provider': provider, 'operation': operation}
        self.emit('llm.before', str(kwargs.get('model') or provider), dict(payload, cassette=info), call_id)
        return call_id

    def model_after(self, provider, operation, name, response, call_id, info, chunks=None):
        if self.sink is None:
            return
        from ..instrument.extract import StreamState, after_payload
        try:
            if chunks is not None:
                state = StreamState(provider, self.capture)
                for chunk in chunks:
                    state.add(chunk)
                payload = after_payload(provider, operation, None, self.capture, state)
            else:
                payload = after_payload(provider, operation, response, self.capture)
        except Exception:
            payload = {'provider': provider}
        self.emit('llm.after', name, dict(payload, cassette=info), call_id)

    def model_error(self, provider, name, error, call_id, info):
        self.emit('llm.error', name, {'provider': provider, 'error_type': error['type'], 'error': error['message'][:500],
                                      'success': False, 'cassette': info}, call_id)


# ---------------------------------------------------------------------------------------
# Record and replay sessions

class _Mode:
    mode = None

    def __init__(self, events, redaction):
        self.events = events
        self.redaction = configured_mode() if redaction is None else redaction
        self.lock = threading.RLock()

    def redact(self, value):
        value, count = redact_value(value, self.redaction)
        return value, count

    # Hooks call these; `call` invokes the real model or tool.
    def model(self, provider, operation, call, kwargs):
        raise NotImplementedError

    async def amodel(self, provider, operation, call, kwargs):
        raise NotImplementedError


class Recording(_Mode):
    mode = 'record'

    def __init__(self, cassette, path, events, redaction, store_requests):
        super().__init__(events, redaction)
        self.cassette, self.path, self.store_requests = cassette, path, store_requests
        self.positions = Counter()
        self.cassette.meta.setdefault('redaction', self.redaction)
        self.cassette.meta['store_requests'] = bool(store_requests)

    def _reserve(self, kind, name, path, fingerprint, request):
        with self.lock:
            entry = {'index': len(self.cassette.entries), 'type': kind, 'name': name, 'span_path': path,
                     'position': self.positions[path], 'parent': _parent(), 'fingerprint': fingerprint}
            self.positions[path] += 1
            stored, count = self.redact(request if self.store_requests else _summary(request))
            entry['request'] = stored
            entry['redacted'] = count
            self.cassette.entries.append(entry)
            return entry

    def _store(self, entry, **fields):
        with self.lock:
            for key, value in fields.items():
                value, count = self.redact(value)
                entry[key] = value
                entry['redacted'] += count

    # -- model calls
    def _model_start(self, provider, operation, kwargs):
        name = str(kwargs.get('model') or provider)
        request = normalize_model_request(provider, operation, kwargs)
        entry = self._reserve('model', name, _span_path(f'model:{name}'),
                              model_fingerprint(provider, operation, kwargs), request)
        entry.update(provider=provider, operation=operation, stream=kwargs.get('stream') is True)
        if _wants_raw(kwargs):
            entry['raw'] = True
        info = {'mode': 'record', 'run_id': self.cassette.run_id, 'entry': entry['index']}
        entry['call_id'] = self.events.model_before(provider, operation, kwargs, info)
        return entry, name, info, time.perf_counter()

    def _model_done(self, entry, name, info, started, result):
        if entry.get('raw') and entry['stream']:
            entry['unsupported'] = 'raw streaming response'  # passed through; not replayable
            return result
        if entry['stream']:
            return _RecordingStream(result, self, entry, name, info, started)
        parsed = result
        if entry.get('raw') and callable(getattr(result, 'parse', None)):
            parsed = result.parse()  # LangChain and others ask the SDK for the raw HTTP response
        self._store(entry, response=plain(parsed))
        entry['response_type'] = type_name(parsed)
        entry['duration_ms'] = round((time.perf_counter() - started) * 1000, 3)
        self.events.model_after(entry['provider'], entry['operation'], name, parsed, entry['call_id'], info)
        return result

    def _model_failed(self, entry, name, info, exc):
        self._store(entry, error=error_record(exc))
        self.events.model_error(entry['provider'], name, entry['error'], entry['call_id'], info)

    def model(self, provider, operation, call, kwargs):
        entry, name, info, started = self._model_start(provider, operation, kwargs)
        try:
            result = call()
        except Exception as exc:
            self._model_failed(entry, name, info, exc)
            raise
        return self._model_done(entry, name, info, started, result)

    async def amodel(self, provider, operation, call, kwargs):
        entry, name, info, started = self._model_start(provider, operation, kwargs)
        try:
            result = await call()
        except Exception as exc:
            self._model_failed(entry, name, info, exc)
            raise
        return self._model_done(entry, name, info, started, result)

    def stream_done(self, entry, name, info, started, chunks, exc=None):
        self._store(entry, chunks=[plain(c) for c in chunks])
        entry['chunk_type'] = type_name(chunks[0]) if chunks else None
        entry['duration_ms'] = round((time.perf_counter() - started) * 1000, 3)
        if exc is not None:
            self._store(entry, error=error_record(exc))
            self.events.model_error(entry['provider'], name, entry['error'], entry['call_id'], info)
        else:
            self.events.model_after(entry['provider'], entry['operation'], name, None, entry['call_id'], info,
                                    chunks=chunks)

    # -- tool calls
    def _tool_start(self, name, arguments):
        entry = self._reserve('tool', name, _span_path(f'tool:{name}'), tool_fingerprint(name, arguments),
                              normalize_tool_request(name, arguments))
        entry['call_id'] = uuid.uuid4().hex
        info = {'mode': 'record', 'run_id': self.cassette.run_id, 'entry': entry['index']}
        self.events.emit('tool.before', name, {'arguments': plain(arguments), 'cassette': info}, entry['call_id'])
        token = _STACK.set(_STACK.get() + ((f'tool:{name}', entry['index']),))
        return entry, info, token, time.perf_counter()

    def _tool_end(self, entry, info, token, started, result=None, exc=None):
        _STACK.reset(token)
        entry['duration_ms'] = round((time.perf_counter() - started) * 1000, 3)
        if exc is not None:
            self._store(entry, error=error_record(exc))
            self.events.emit('tool.error', entry['name'], {'error': entry['error']['message'][:500],
                                                           'error_type': entry['error']['type'], 'success': False,
                                                           'cassette': info}, entry['call_id'])
        else:
            self._store(entry, result=plain(result))
            self.events.emit('tool.after', entry['name'], {'result': plain(result), 'success': True, 'cassette': info},
                             entry['call_id'])

    def tool(self, name, fn, arguments, args, kwargs):
        entry, info, token, started = self._tool_start(name, arguments)
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            self._tool_end(entry, info, token, started, exc=exc)
            raise
        self._tool_end(entry, info, token, started, result)
        return result

    async def atool(self, name, fn, arguments, args, kwargs):
        entry, info, token, started = self._tool_start(name, arguments)
        try:
            result = await fn(*args, **kwargs)
        except Exception as exc:
            self._tool_end(entry, info, token, started, exc=exc)
            raise
        self._tool_end(entry, info, token, started, result)
        return result

    def close(self):
        self.cassette.meta['completed_at'] = time.time()
        return self.cassette.save(self.path) if self.path is not None else None


def _wants_raw(kwargs):
    headers = kwargs.get('extra_headers')
    if not isinstance(headers, dict):
        return False
    return any(str(k).lower() == 'x-stainless-raw-response' and str(v).lower() in ('true', 'raw')
               for k, v in headers.items())


class RawResponse:
    """Stands in for the SDK's raw HTTP response when the caller asked for one; `.parse()` gives the answer."""

    status_code = 200
    http_response = None

    def __init__(self, parsed):
        self._parsed = parsed
        self.headers = {}

    def parse(self, **_):
        return self._parsed


def _as_requested(result, kwargs):
    if _wants_raw(kwargs) and kwargs.get('stream') is not True:
        return RawResponse(result)
    return result


def _summary(request):
    """What is kept of a request when requests are not stored: shape only, no content."""
    messages = request.get('messages', request.get('input'))
    summary = {'name': request.get('name'), 'model': request.get('model'), 'provider': request.get('provider'),
               'operation': request.get('operation')}
    if isinstance(messages, list):
        summary['message_count'] = len(messages)
        last = messages[-1] if messages else None
        if isinstance(last, dict):
            summary['last_role'] = last.get('role') or last.get('type')
    if isinstance(request.get('tools'), list):
        summary['tools'] = [t.get('name') or (t.get('function') or {}).get('name')
                            for t in request['tools'] if isinstance(t, dict)]
    if isinstance(request.get('arguments'), dict):
        summary['argument_names'] = sorted(request['arguments'])
    return {k: v for k, v in summary.items() if v is not None}


class Replay(_Mode):
    mode = 'replay'

    def __init__(self, cassette, events, miss, stub, path=None):
        if miss not in MISS_POLICIES:
            raise ValueError(f'miss policy must be one of {", ".join(MISS_POLICIES)}')
        super().__init__(events, cassette.meta.get('redaction') if cassette.meta.get('redaction') in
                         ('off', 'secrets', 'strict') else None)
        self.cassette, self.miss, self.stub, self.path = cassette, miss, stub or default_stub, path
        self.by_fingerprint = defaultdict(list)
        self.by_path = defaultdict(list)
        for entry in cassette.entries:
            if entry.get('unsupported'):
                continue
            self.by_fingerprint[entry.get('fingerprint')].append(entry)
            self.by_path[entry.get('span_path')].append(entry)
        self.used, self.covered = set(), set()
        self.seen = Counter()
        self.counts = Counter()
        self.divergences = []
        self.tools_called = []
        self.report_data = None

    def _children(self, index):
        found, frontier = set(), {index}
        while frontier:
            frontier = {e['index'] for e in self.cassette.entries if e.get('parent') in frontier} - found
            found |= frontier
        return found

    def _match(self, kind, name, path, fingerprint, stream=None):
        with self.lock:
            position = self.seen[path]
            self.seen[path] += 1
            free = [e for e in self.by_fingerprint.get(fingerprint, ())
                    if e['index'] not in self.used and e['index'] not in self.covered and e['type'] == kind]
            if free:
                entry = next((e for e in free if e['span_path'] == path), free[0])
                how = 'exact'
            else:
                same = self.by_path.get(path, ())
                entry = same[position] if position < len(same) else None
                if (entry is None or entry['index'] in self.used or entry['index'] in self.covered
                        or entry['type'] != kind or entry['name'] != name
                        or (stream is not None and bool(entry.get('stream')) != stream)):
                    entry = None
                how = 'position' if entry is not None else 'miss'
            if entry is not None:
                self.used.add(entry['index'])
                if kind == 'tool':
                    self.covered |= self._children(entry['index'])
            self.counts[how] += 1
            return entry, how, position

    def _diverged(self, kind, entry, name, path, position, request):
        replayed, _ = self.redact(request)
        if entry is not None:
            recorded = entry.get('request') or {}
            full = self.cassette.meta.get('store_requests', True)
            diff = request_diff(recorded, replayed if full else _summary(replayed))
            self.divergences.append({'kind': 'request_changed', 'type': kind, 'name': name, 'span_path': path,
                                     'position': position, 'entry': entry['index'], 'differences': diff})
        else:
            self.divergences.append({'kind': 'unrecorded_call', 'type': kind, 'name': name, 'span_path': path,
                                     'position': position, 'policy': self.miss, 'request': _clip(replayed)})

    def _info(self, entry, how, fingerprint):
        return {'mode': 'replay', 'run_id': self.cassette.run_id, 'match': how,
                'entry': entry['index'] if entry else None, 'fingerprint': fingerprint}

    # -- model calls
    def _model_lookup(self, provider, operation, kwargs):
        name = str(kwargs.get('model') or provider)
        path = _span_path(f'model:{name}')
        fingerprint = model_fingerprint(provider, operation, kwargs)
        stream = kwargs.get('stream') is True
        entry, how, position = self._match('model', name, path, fingerprint, stream)
        request = normalize_model_request(provider, operation, kwargs)
        if how != 'exact':
            self._diverged('model', entry, name, path, position, request)
        info = self._info(entry, how, fingerprint)
        call_id = self.events.model_before(provider, operation, kwargs, info)
        return entry, how, name, request, info, call_id, stream

    def _serve_model(self, entry, provider, operation, name, info, call_id):
        if entry.get('error') and not entry.get('chunks'):
            self.events.model_error(provider, name, entry['error'], call_id, info)
            raise_recorded(entry['error'])
        if entry.get('stream'):
            chunks = [revive(c, entry.get('chunk_type')) for c in entry.get('chunks') or []]
            self.events.model_after(provider, operation, name, None, call_id, info, chunks=chunks)
            return _ReplayStream(chunks, entry.get('error'))
        response = revive(entry.get('response'), entry.get('response_type'))
        self.events.model_after(provider, operation, name, response, call_id, info)
        return response

    def _stub_model(self, provider, operation, name, request, info, call_id, stream):
        value = self.stub('model', name, request)
        self.events.emit('llm.after', name, {'provider': provider, 'replay_stub': True, 'cassette': info}, call_id)
        if stream:
            return _ReplayStream([])
        return wrap(copy.deepcopy(value)) if isinstance(value, dict) else value

    def _finish_model(self, entry, provider, operation, name, request, info, call_id, stream):
        if entry is not None:
            return self._serve_model(entry, provider, operation, name, info, call_id)
        if self.miss == 'stub':
            return self._stub_model(provider, operation, name, request, info, call_id, stream)
        raise ReplayMiss(f'no recorded response for model call {name} at {_span_path(f"model:{name}")}')

    def model(self, provider, operation, call, kwargs):
        entry, how, name, request, info, call_id, stream = self._model_lookup(provider, operation, kwargs)
        if entry is None and self.miss == 'passthrough':
            self.counts['external_calls'] += 1
            return call()
        return _as_requested(self._finish_model(entry, provider, operation, name, request, info, call_id, stream),
                             kwargs)

    async def amodel(self, provider, operation, call, kwargs):
        entry, how, name, request, info, call_id, stream = self._model_lookup(provider, operation, kwargs)
        if entry is None and self.miss == 'passthrough':
            self.counts['external_calls'] += 1
            return await call()
        return _as_requested(self._finish_model(entry, provider, operation, name, request, info, call_id, stream),
                             kwargs)

    # -- tool calls
    def _tool_lookup(self, name, arguments):
        path = _span_path(f'tool:{name}')
        fingerprint = tool_fingerprint(name, arguments)
        top = _parent() is None
        entry, how, position = self._match('tool', name, path, fingerprint)
        if top:
            with self.lock:
                self.tools_called.append(name)
        if how != 'exact':
            self._diverged('tool', entry, name, path, position, normalize_tool_request(name, arguments))
        info = self._info(entry, how, fingerprint)
        call_id = uuid.uuid4().hex
        self.events.emit('tool.before', name, {'arguments': plain(arguments), 'cassette': info}, call_id)
        return entry, info, call_id

    def _serve_tool(self, entry, name, info, call_id):
        if entry.get('error'):
            self.events.emit('tool.error', name, {'error': entry['error']['message'][:500],
                                                  'error_type': entry['error']['type'], 'success': False,
                                                  'cassette': info}, call_id)
            raise_recorded(entry['error'])
        result = copy.deepcopy(entry.get('result'))
        self.events.emit('tool.after', name, {'result': result, 'success': True, 'cassette': info}, call_id)
        return result

    def _tool_miss(self, name, arguments, info, call_id):
        if self.miss == 'stub':
            value = self.stub('tool', name, normalize_tool_request(name, arguments))
            self.events.emit('tool.after', name, {'result': value, 'replay_stub': True, 'cassette': info}, call_id)
            return value
        raise ReplayMiss(f'no recorded result for tool call {name} at {_span_path(f"tool:{name}")}')

    def tool(self, name, fn, arguments, args, kwargs):
        entry, info, call_id = self._tool_lookup(name, arguments)
        if entry is not None:
            return self._serve_tool(entry, name, info, call_id)
        if self.miss == 'passthrough':
            self.counts['external_calls'] += 1
            return fn(*args, **kwargs)
        return self._tool_miss(name, arguments, info, call_id)

    async def atool(self, name, fn, arguments, args, kwargs):
        entry, info, call_id = self._tool_lookup(name, arguments)
        if entry is not None:
            return self._serve_tool(entry, name, info, call_id)
        if self.miss == 'passthrough':
            self.counts['external_calls'] += 1
            return await fn(*args, **kwargs)
        return self._tool_miss(name, arguments, info, call_id)

    def network_blocked(self, address):
        with self.lock:
            self.counts['network_blocked'] += 1
            self.divergences.append({'kind': 'network_blocked', 'address': _clip(str(address[0] if isinstance(
                address, tuple) and address else address))})

    def report(self):
        """The divergence report; final once the replay block has ended."""
        with self.lock:
            unused = [e for e in self.cassette.entries
                      if e['index'] not in self.used and e['index'] not in self.covered]
            divergences = list(self.divergences) + [
                {'kind': 'unused_recording', 'type': e['type'], 'name': e['name'], 'span_path': e['span_path'],
                 'position': e.get('position'), 'entry': e['index']} for e in unused]
            recorded_tools = self.cassette.tool_sequence()
            return {
                'schema_version': 1, 'run_id': self.cassette.run_id,
                'cassette': str(self.path) if self.path else None, 'miss_policy': self.miss,
                'requests': sum(self.counts[k] for k in ('exact', 'position', 'miss')),
                'matched': {'exact': self.counts['exact'], 'position': self.counts['position']},
                'misses': self.counts['miss'], 'external_calls': self.counts['external_calls'],
                'network_blocked': self.counts['network_blocked'],
                'recorded_entries': len(self.cassette.entries), 'unused_entries': len(unused),
                'tool_sequence': list(self.tools_called), 'recorded_tool_sequence': recorded_tools,
                'same_tool_sequence': list(self.tools_called) == recorded_tools,
                'identical': not divergences, 'divergences': divergences,
            }

    def close(self):
        self.report_data = self.report()
        if self.events.sink is not None:
            summary = {k: v for k, v in self.report_data.items() if k != 'divergences'}
            summary['divergence_count'] = len(self.report_data['divergences'])
            summary['divergence_kinds'] = dict(Counter(d['kind'] for d in self.report_data['divergences']))
            self.events.emit('cassette.report', self.cassette.run_id, summary, None)
        return self.report_data


# ---------------------------------------------------------------------------------------
# Streams

class _RecordingStream:
    """Pass a provider stream through unchanged and record every chunk."""

    def __init__(self, stream, recording, entry, name, info, started):
        self._stream, self._recording, self._entry = stream, recording, entry
        self._name, self._info, self._started = name, info, started
        self._chunks, self._done = [], False

    def _finish(self, exc=None):
        if not self._done:
            self._done = True
            self._recording.stream_done(self._entry, self._name, self._info, self._started, self._chunks, exc)

    def __iter__(self):
        return self

    def __next__(self):
        try:
            chunk = next(self._stream) if hasattr(self._stream, '__next__') else next(iter(self._stream))
        except StopIteration:
            self._finish()
            raise
        except Exception as exc:
            self._finish(exc)
            raise
        self._chunks.append(chunk)
        return chunk

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            chunk = await self._stream.__anext__()
        except StopAsyncIteration:
            self._finish()
            raise
        except Exception as exc:
            self._finish(exc)
            raise
        self._chunks.append(chunk)
        return chunk

    def close(self):
        self._finish()
        if hasattr(self._stream, 'close'):
            return self._stream.close()

    async def aclose(self):
        self._finish()
        closer = getattr(self._stream, 'aclose', None) or getattr(self._stream, 'close', None)
        if closer is not None:
            result = closer()
            if inspect.isawaitable(result):
                await result

    def __enter__(self):
        if hasattr(self._stream, '__enter__'):
            self._stream.__enter__()
        return self

    def __exit__(self, *exc_info):
        self._finish(exc_info[1] if isinstance(exc_info[1], Exception) else None)
        return self._stream.__exit__(*exc_info) if hasattr(self._stream, '__exit__') else False

    async def __aenter__(self):
        if hasattr(self._stream, '__aenter__'):
            await self._stream.__aenter__()
        return self

    async def __aexit__(self, *exc_info):
        self._finish(exc_info[1] if isinstance(exc_info[1], Exception) else None)
        return await self._stream.__aexit__(*exc_info) if hasattr(self._stream, '__aexit__') else False

    def __getattr__(self, item):
        return getattr(self._stream, item)


class _ReplayStream:
    """Recorded chunks, iterable with `for` and `async for`, usable as a context manager."""

    def __init__(self, chunks, error=None):
        self._chunks, self._error, self._i = list(chunks), error, 0

    def _next(self):
        if self._i < len(self._chunks):
            self._i += 1
            return self._chunks[self._i - 1]
        if self._error:
            error, self._error = self._error, None
            raise_recorded(error)
        return None

    def __iter__(self):
        return self

    def __next__(self):
        if self._i >= len(self._chunks) and not self._error:
            raise StopIteration
        return self._next()

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self._i >= len(self._chunks) and not self._error:
            raise StopAsyncIteration
        return self._next()

    def close(self):
        self._i = len(self._chunks)

    async def aclose(self):
        self.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False


# ---------------------------------------------------------------------------------------
# Hooks: SDK create() methods and tool functions route through the active cassette.

def active():
    """The active Recording or Replay, or None."""
    return _ACTIVE


def _hook(original, provider, operation):
    if inspect.iscoroutinefunction(original):
        async def async_create(*args, **kwargs):
            mode = _ACTIVE
            if mode is None:
                return await original(*args, **kwargs)
            return await mode.amodel(provider, operation, lambda: original(*args, **kwargs), kwargs)
        wrapper = async_create
    else:
        def wrapper(*args, **kwargs):
            mode = _ACTIVE
            if mode is None:
                return original(*args, **kwargs)
            return mode.model(provider, operation, lambda: original(*args, **kwargs), kwargs)
    functools.update_wrapper(wrapper, original)
    setattr(wrapper, MARK, original)
    return wrapper


def wrap_client(client):
    """Route one OpenAI/Anthropic client object (or anything shaped like one) through cassettes."""
    from ..instrument import _resource
    from ..instrument.extract import PROVIDERS
    wrapped = 0
    for provider, spec in PROVIDERS.items():
        for operation, path in spec['client_paths'].items():
            resource = _resource(client, path)
            method = getattr(resource, 'create', None) if resource is not None else None
            if method is None or not callable(method) or getattr(method, MARK, None) is not None:
                continue
            setattr(resource, 'create', _hook(method, provider, operation))
            wrapped += 1
    if not wrapped:
        raise TypeError('No OpenAI or Anthropic create() method found on this client (or it is already wrapped)')
    return client


_patched = []
_patch_lock = threading.Lock()


def patch_sdks(importer=None):
    """Patch the installed SDK classes; returns the patched names. Idempotent."""
    from ..instrument.extract import PROVIDERS
    importer = importer or importlib.import_module
    done = []
    with _patch_lock:
        for provider, spec in PROVIDERS.items():
            for operation, (module_name, class_names) in spec['class_paths'].items():
                try:
                    module = importer(module_name)
                except ImportError:
                    continue
                for class_name in class_names:
                    cls = getattr(module, class_name, None)
                    method = cls.__dict__.get('create') if cls is not None else None
                    if method is None or getattr(method, MARK, None) is not None:
                        continue
                    setattr(cls, 'create', _hook(method, provider, operation))
                    _patched.append((cls, method))
                    done.append(f'{module_name}.{class_name}.create')
    return done


def unpatch_sdks():
    with _patch_lock:
        while _patched:
            cls, method = _patched.pop()
            setattr(cls, 'create', method)


def _bind(fn, args, kwargs):
    try:
        bound = inspect.signature(fn).bind(*args, **kwargs)
        return dict(bound.arguments)
    except (TypeError, ValueError):
        return {'args': list(args), 'kwargs': dict(kwargs)}


def tool(fn=None, *, name=None):
    """Decorate a tool function so its calls are recorded and replayed. A no-op with no cassette active."""
    if fn is None:
        return lambda f: tool(f, name=name)
    tool_name = name or getattr(fn, '__name__', 'tool')
    if inspect.iscoroutinefunction(fn):
        @functools.wraps(fn)
        async def async_tool(*args, **kwargs):
            mode = _ACTIVE
            if mode is None:
                return await fn(*args, **kwargs)
            return await mode.atool(tool_name, fn, _bind(fn, args, kwargs), args, kwargs)
        return async_tool

    @functools.wraps(fn)
    def sync_tool(*args, **kwargs):
        mode = _ACTIVE
        if mode is None:
            return fn(*args, **kwargs)
        return mode.tool(tool_name, fn, _bind(fn, args, kwargs), args, kwargs)
    return sync_tool


def call_tool(name, fn, arguments):
    """Call `fn(**arguments)` as tool `name` through the active cassette (sync tools)."""
    mode = _ACTIVE
    if mode is None:
        return fn(**arguments)
    return mode.tool(name, fn, dict(arguments), (), dict(arguments))


async def acall_tool(name, fn, arguments):
    mode = _ACTIVE
    if mode is None:
        return await fn(**arguments)
    return await mode.atool(name, fn, dict(arguments), (), dict(arguments))


# ---------------------------------------------------------------------------------------
# Offline guard

def _loopback(host):
    if isinstance(host, bytes):
        host = host.decode('ascii', 'replace')
    if host is None or host in ('', 'localhost', 'localhost.'):
        return True
    try:
        return ipaddress.ip_address(str(host).split('%', 1)[0]).is_loopback
    except ValueError:
        return False


@contextlib.contextmanager
def offline(on_block=None):
    """Refuse every non-loopback connection and DNS lookup inside the block."""
    original_connect, original_connect_ex = socket.socket.connect, socket.socket.connect_ex
    original_getaddrinfo = socket.getaddrinfo

    def check(address):
        if isinstance(address, tuple) and address and not _loopback(address[0]):
            if on_block is not None:
                on_block(address)
            raise NetworkBlocked(f'agent-tracer replay is offline: connection to {address[0]!r} blocked')

    def connect(self, address):
        check(address)
        return original_connect(self, address)

    def connect_ex(self, address):
        check(address)
        return original_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        check((host,))
        return original_getaddrinfo(host, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo
    try:
        yield
    finally:
        socket.socket.connect, socket.socket.connect_ex = original_connect, original_connect_ex
        socket.getaddrinfo = original_getaddrinfo


# ---------------------------------------------------------------------------------------
# Public context managers

def _activate(mode):
    global _ACTIVE
    with _ACTIVE_LOCK:
        if _ACTIVE is not None:
            raise RuntimeError(f'a cassette is already active ({_ACTIVE.mode}); nest record/replay is not supported')
        _ACTIVE = mode


def _deactivate():
    global _ACTIVE
    with _ACTIVE_LOCK:
        _ACTIVE = None


@contextlib.contextmanager
def record(run_id=None, *, path=None, directory=None, session=None, tracer=None, telemetry=None, redaction=None,
           store_requests=True, capture_content=False, sdks=True, importer=None):
    """Record every model and tool call in the block into a cassette; saved when the block ends.

    `run_id` defaults to the trace session's ID when `session` is given. With `session` (or
    `telemetry`), the calls are also traced as llm.* / tool.* events, and each cassette entry
    carries the call_id of its events. `path=None` with `directory=False` keeps it in memory.
    """
    if run_id is None:
        run_id = getattr(session, 'id', None) or getattr(telemetry, 'session_id', None) or new_run_id()
    cassette = Cassette(run_id, meta={'created_at': time.time()})
    sid = getattr(session, 'id', None) or getattr(telemetry, 'session_id', None)
    if sid:
        cassette.meta['trace_session_id'] = sid
    if path is None and directory is not False:
        path = resolve(cassette.run_id, directory)
    recording = Recording(cassette, path, _Events(session, tracer, telemetry, capture_content), redaction,
                          store_requests)
    patched = patch_sdks(importer) if sdks else []
    _activate(recording)
    try:
        yield recording
    finally:
        _deactivate()
        if patched:
            unpatch_sdks()
        recording.close()


@contextlib.contextmanager
def replay(ref, *, miss='fail', directory=None, session=None, tracer=None, telemetry=None, stub=None,
           network=False, sdks=True, importer=None, report_path=None, capture_content=False):
    """Serve recorded responses for every model and tool call in the block.

    `ref` is a run ID, a cassette path or a Cassette. Network access other than loopback is
    refused inside the block unless `network=True` (implied by miss='passthrough').
    The report is available from `.report()` and is written to `report_path` if given.
    """
    if isinstance(ref, Cassette):
        cassette, path = ref, None
    else:
        path = resolve(ref, directory)
        if not path.is_file():
            raise FileNotFoundError(f'no cassette for {ref!r} at {path}; record one with `agent-tracer record`')
        cassette = Cassette.load(path)
    run = Replay(cassette, _Events(session, tracer, telemetry, capture_content), miss, stub, path)
    patched = patch_sdks(importer) if sdks else []
    guard = contextlib.nullcontext() if network or miss == 'passthrough' else offline(run.network_blocked)
    _activate(run)
    try:
        with guard:
            yield run
    finally:
        _deactivate()
        if patched:
            unpatch_sdks()
        report = run.close()
        if report_path:
            Path(report_path).write_text(json.dumps(report, indent=2) + '\n', encoding='utf-8')

