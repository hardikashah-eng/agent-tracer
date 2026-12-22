# Record llm.after when a traced stream's loop is left early

Date: 2026-12-22 · Status: proposed · Area: `backend/instrument/__init__.py` (`_StreamProxy`)

## Problem

`instrument()` / `autoinstrument()` wrap a streaming `create(stream=True)` result in
`_StreamProxy`, which emits `llm.after` when the stream is exhausted, raises, is closed
(`close()` / `aclose()`), or leaves a `with` block. `__iter__` and `__aiter__` returned the
proxy itself. The most common early exit, a plain loop the caller leaves part-way,

```python
for chunk in client.chat.completions.create(..., stream=True):
    if done(chunk):
        break
```

hits none of those paths, so the call keeps its `llm.before` and never gets an `llm.after`
(nor an `llm.error`). In the trace it stays pending for the rest of the session, its usage
is missing, and pairing-based views (usage report, advisor) count it as unfinished.

## Change

`__iter__` now returns a generator over the proxy's own `__next__`, and `__aiter__` an async
generator over `__anext__`, each with a `finally` that calls `_finish(complete=False)`.

- Exhausted or failed streams: `__next__` / `__anext__` already called `_finish`, so the
  `finally` is a no-op (`_finish` is idempotent). One `llm.after`, as before.
- `break`, `return`, or an exception in the loop body: the loop drops the generator, which
  closes it, so `llm.after` is recorded with `stream_complete: False` and the chunks seen.
  A caller exception is not a model failure, so it is not recorded as `llm.error`.
- `async for`: asyncio's async-generator finalizer schedules `aclose()` on the loop's next
  pass, so `llm.after` lands one loop iteration later rather than at the `break`.
- `next(stream)`, `with`, `close()`, `aclose()` and attribute pass-through are unchanged.

The underlying provider stream is not closed: leaving a loop over the SDK's own `Stream`
does not close it either, and the proxy must not change what the agent sees.

## Alternatives considered

- `__del__` on the proxy: fires only when the caller drops the stream object itself, which
  often never happens (it is held in a local or attribute), and runs at unpredictable times
  during interpreter shutdown. Rejected.
- `weakref.finalize`: same timing problem as `__del__`.

## Trade-offs and assumptions

- A caller that breaks out of a loop and later resumes iterating the same stream gets the
  remaining chunks, but `llm.after` was already recorded at the first break, so the later
  chunks' usage is not counted. Resuming after a break is rare for model streams.
- Recording at the `break` itself relies on CPython reference counting closing the generator
  at once. On PyPy or when a traceback keeps the frame alive, it is recorded when the
  generator is collected.
- The async path needs an event loop that installs async-generator hooks (asyncio and trio
  both do).

## Tests

`tests/test_instrument_stream_abandoned.py` (no FastAPI or pytest-asyncio): break, return
and exception in the loop body (sync), break in `async for`, and guards that exhaustion,
`with` + `close()` after a break, and manual `next()` still record exactly once.
