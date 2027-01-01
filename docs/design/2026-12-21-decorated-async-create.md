# Trace async SDK calls behind a synchronous decorator

Date: 2026-12-21 · Area: `backend/instrument/__init__.py` · Status: fix

## Problem

`instrument()` and `autoinstrument()` choose between an async and a sync wrapper with
`inspect.iscoroutinefunction(create)`. The OpenAI and Anthropic SDKs decorate their async
`create()` (`AsyncCompletions`, `AsyncResponses`, `AsyncMessages`) with `required_args`, a plain
`functools.wraps` function that returns the coroutine. `iscoroutinefunction` does not follow
`__wrapped__`, so the async method looks synchronous and gets the sync wrapper. With
`AsyncOpenAI` / `AsyncAnthropic`:

- a normal call records `llm.after` before the request has run: no usage, no finish reason,
  near-zero duration;
- a failed call (rate limit, timeout) is recorded as `llm.after`, never `llm.error`;
- `await client.messages.create(..., stream=True)` raises
  `TypeError: object _StreamProxy can't be used in 'await' expression`, so instrumentation
  breaks the agent, against the module's own promise that recording never breaks the call.

The existing tests use fakes with a bare `async def create`, so they never saw the decorator.

## Change

1. `_is_async(original)` also checks `inspect.unwrap(original)`, so a `functools.wraps` decorator
   over an `async def` gets the async wrapper (and the wrapped method still reads as a
   coroutine function).
2. Both paths share one `settle()` coroutine that awaits the call and then records
   `llm.after` / `llm.error` and wraps streams.
3. Fallback: if the sync wrapper's call returns an awaitable anyway (a decorator without
   `__wrapped__`), it returns `settle(...)` so recording happens on `await`.

## Trade-offs and assumptions

- Detection follows `__wrapped__`; a decorator without it is covered only by the runtime
  fallback, whose `llm.before` timestamp is the call, not the await (usually the same moment).
- The fallback relies on sync SDK methods never returning awaitables, which holds for both SDKs.
- No real SDK is installed in this environment; the fake reproduces the `required_args` shape
  (sync `functools.wraps` wrapper returning the coroutine) rather than importing it.

## Tests

`tests/test_instrument_decorated_async.py` (no FastAPI, no pytest-asyncio): usage recorded after
the await, `llm.error` on failure, awaitable async stream, `autoinstrument` on the decorated
class method, and the opaque-decorator fallback. Six of the seven fail on main.
