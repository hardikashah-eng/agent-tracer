"""Trace OpenAI and Anthropic SDK calls with no change to the agent's own code.

Three ways in, from least to most explicit:

    python -m backend.instrument my_agent.py --flag      # run a script with both SDKs patched
    from backend.instrument import autoinstrument; autoinstrument()   # patch the SDK classes
    client = instrument(OpenAI(), session=s)             # wrap one client object

Each model call becomes `llm.before` / `llm.after` (or `llm.error`) with the model, tool
names offered and called, finish reason and the provider's token usage. Prompts and
completions are not recorded unless `capture_content=True`. Streaming responses are
recorded when the stream is exhausted or closed, or when a
`for` / `async for` loop over it is left early. A failure to record never breaks the call.
"""
import inspect
import logging
import uuid

from .extract import PROVIDERS, after_payload, before_payload, error_payload, StreamState

log = logging.getLogger('agent_tracer.instrument')
MARK = '_agent_tracer_original'


class TracerSink:
    """Record into an in-process tracer session (same process as the API)."""

    def __init__(self, session, tracer=None):
        if tracer is None:
            from ..tracer import tracer
        self.tracer, self.session = tracer, session

    def emit(self, kind, name, payload, call_id):
        self.tracer.emit(self.session, kind, name, dict(payload, call_id=call_id))


class TelemetrySink:
    """Record through the token-protected external API (backend.external_client.TelemetryClient)."""

    def __init__(self, client):
        self.client = client

    def emit(self, kind, name, payload, call_id):
        self.client.emit(kind, name, payload, call_id=call_id)


class _Recorder:
    def __init__(self, sink, provider, operation, capture_content):
        self.sink, self.provider, self.operation, self.capture = sink, provider, operation, capture_content
        self.warned = False

    def emit(self, kind, name, payload, call_id):
        try:
            self.sink.emit(kind, name, payload, call_id)
        except Exception as exc:  # recording must never break the agent
            if not self.warned:
                log.warning('agent-tracer could not record %s: %s', kind, exc)
                self.warned = True

    def start(self, kwargs):
        call_id = uuid.uuid4().hex
        try:
            payload = before_payload(self.provider, self.operation, kwargs, self.capture)
        except Exception:
            payload = {'provider': self.provider, 'operation': self.operation}
        name = str(kwargs.get('model') or self.provider)
        self.emit('llm.before', name, payload, call_id)
        return call_id, name

    def finish(self, call_id, name, response=None, state=None):
        try:
            payload = after_payload(self.provider, self.operation, response, self.capture, state)
        except Exception:
            payload = {'provider': self.provider}
        self.emit('llm.after', name, payload, call_id)

    def fail(self, call_id, name, exc):
        self.emit('llm.error', name, error_payload(self.provider, exc), call_id)


class _StreamProxy:
    """Pass a provider stream through unchanged while collecting usage for one llm.after."""

    def __init__(self, stream, recorder, call_id, name):
        self._stream, self._recorder, self._call_id, self._name = stream, recorder, call_id, name
        self._state = StreamState(recorder.provider, recorder.capture)
        self._done = False

    def _finish(self, exc=None, complete=True):
        if self._done:
            return
        self._done = True
        if exc is not None:
            self._recorder.fail(self._call_id, self._name, exc)
        else:
            self._state.complete = complete
            self._recorder.finish(self._call_id, self._name, state=self._state)

    def _seen(self, chunk):
        try:
            self._state.add(chunk)
        except Exception:
            pass
        return chunk

    def __iter__(self):
        # A generator rather than `self`: a `for` loop that the caller leaves early (break,
        # return, an exception in the loop body) drops its only reference to this generator,
        # which closes it, so the call still gets its llm.after (stream_complete False).
        # Returning `self` gave no such signal and left the call pending forever.
        try:
            while True:
                try:
                    chunk = self.__next__()
                except StopIteration:
                    return
                yield chunk
        finally:
            self._finish(complete=False)  # no-op once exhausted or failed

    def __next__(self):
        try:
            chunk = next(self._stream) if hasattr(self._stream, '__next__') else next(iter(self._stream))
        except StopIteration:
            self._finish()
            raise
        except Exception as exc:
            self._finish(exc)
            raise
        return self._seen(chunk)

    def __aiter__(self):
        return self._aiterate()

    async def _aiterate(self):
        # Same as __iter__ for `async for`: the event loop closes an abandoned async
        # generator (asyncio schedules aclose() on its next pass), which records llm.after.
        try:
            while True:
                try:
                    chunk = await self.__anext__()
                except StopAsyncIteration:
                    return
                yield chunk
        finally:
            self._finish(complete=False)  # no-op once exhausted or failed

    async def __anext__(self):
        try:
            chunk = await self._stream.__anext__()
        except StopAsyncIteration:
            self._finish()
            raise
        except Exception as exc:
            self._finish(exc)
            raise
        return self._seen(chunk)

    def close(self):
        self._finish(complete=False)
        if hasattr(self._stream, 'close'):
            return self._stream.close()

    async def aclose(self):
        self._finish(complete=False)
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
        # The provider's own errors are recorded where they surface, in __next__. An
        # exception that reaches here unrecorded was raised by the caller's code inside the
        # `with` block, so the model call itself did not fail: record it as left early.
        self._finish(complete=False)
        if hasattr(self._stream, '__exit__'):
            return self._stream.__exit__(*exc_info)
        return False

    async def __aenter__(self):
        if hasattr(self._stream, '__aenter__'):
            await self._stream.__aenter__()
        return self

    async def __aexit__(self, *exc_info):
        self._finish(complete=False)  # as __exit__: a caller's exception is not the model's
        if hasattr(self._stream, '__aexit__'):
            return await self._stream.__aexit__(*exc_info)
        return False

    def __getattr__(self, item):
        return getattr(self._stream, item)


def _wrap(original, recorder):
    if inspect.iscoroutinefunction(original):
        async def async_wrapper(*args, **kwargs):
            call_id, name = recorder.start(kwargs)
            try:
                result = await original(*args, **kwargs)
            except Exception as exc:
                recorder.fail(call_id, name, exc)
                raise
            if kwargs.get('stream') is True:
                return _StreamProxy(result, recorder, call_id, name)
            recorder.finish(call_id, name, result)
            return result
        wrapper = async_wrapper
    else:
        def wrapper(*args, **kwargs):
            call_id, name = recorder.start(kwargs)
            try:
                result = original(*args, **kwargs)
            except Exception as exc:
                recorder.fail(call_id, name, exc)
                raise
            if kwargs.get('stream') is True:
                return _StreamProxy(result, recorder, call_id, name)
            recorder.finish(call_id, name, result)
            return result
    setattr(wrapper, MARK, original)
    wrapper.__name__ = getattr(original, '__name__', 'create')
    wrapper.__doc__ = getattr(original, '__doc__', None)
    return wrapper


def _resource(client, path):
    obj = client
    for part in path:
        obj = getattr(obj, part, None)
        if obj is None:
            return None
    return obj


def _sink(session, tracer, telemetry):
    if telemetry is not None:
        return TelemetrySink(telemetry)
    if session is None:
        raise ValueError('Pass session= (in-process tracer) or telemetry= (TelemetryClient)')
    return TracerSink(session, tracer)


def instrument(client, *, session=None, tracer=None, telemetry=None, capture_content=False):
    """Wrap one OpenAI/AsyncOpenAI or Anthropic/AsyncAnthropic client object in place; returns it."""
    sink = _sink(session, tracer, telemetry)
    wrapped = 0
    for provider, spec in PROVIDERS.items():
        for operation, path in spec['client_paths'].items():
            resource = _resource(client, path)
            method = getattr(resource, 'create', None) if resource is not None else None
            if method is None or getattr(method, MARK, None) is not None or not callable(method):
                continue
            setattr(resource, 'create', _wrap(method, _Recorder(sink, provider, operation, capture_content)))
            wrapped += 1
    if not wrapped:
        raise TypeError('No OpenAI or Anthropic create() method found on this client (or it is already instrumented)')
    return client


def uninstrument(client):
    for spec in PROVIDERS.values():
        for path in spec['client_paths'].values():
            resource = _resource(client, path)
            method = resource.__dict__.get('create') if resource is not None and hasattr(resource, '__dict__') else None
            if method is not None and getattr(method, MARK, None) is not None:
                del resource.__dict__['create']
    return client


_patched = []


def autoinstrument(*, session=None, tracer=None, telemetry=None, capture_content=False, importer=None):
    """Patch the installed SDK classes so every client in this process is traced; returns patched names."""
    import importlib
    importer = importer or importlib.import_module
    sink = _sink(session, tracer, telemetry)
    done = []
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
                setattr(cls, 'create', _wrap(method, _Recorder(sink, provider, operation, capture_content)))
                _patched.append((cls, method))
                done.append(f'{module_name}.{class_name}.create')
    return done


def unpatch_all():
    while _patched:
        cls, method = _patched.pop()
        setattr(cls, 'create', method)
