# Stream context manager: the caller's exception is not the model's error

**Status:** proposed, 2026-12-24

## Problem

`_StreamProxy.__exit__` / `__aexit__` passed any exception leaving a `with` (or `async with`)
block to `_finish`, which recorded `llm.error`. The provider's own stream errors are already
recorded earlier, in `__next__` / `__anext__`, and `_finish` runs only once. So an exception
that reaches `__exit__` with the call still open can only have come from the caller's code in
the block, for example a parser that fails on the first chunk:

```python
with client.chat.completions.create(model=..., messages=..., stream=True) as stream:
    for chunk in stream:
        handle(chunk)          # raises ValueError
```

The trace showed `llm.error` (`error_type: ValueError`, the caller's message, no status code)
for a model call that streamed fine, and lost the `llm.after` with its token usage and chunk
count. Error counts and cost for that run were both wrong.

## Change

`__exit__` and `__aexit__` always finish the call as left early: `llm.after` with
`stream_complete: false` and whatever usage the chunks read so far carried — the same record
as `stream.close()`. The exception still propagates, and the SDK stream's own `__exit__`
still receives it.

## Relation to open work

PR #101 makes a `for` / `async for` loop that is left early (including by an exception in
the loop body) finish the call from the iterator's `finally`. With #101 merged, the
`with` + `for` case above is recorded by that path before `__exit__` runs; this change still
covers what #101 cannot see: an exception raised in the `with` block outside a loop (before
reading, or between manual `next()` calls). The two edit different hunks.

## Trade-offs

- An exception raised by a method reached through `__getattr__` on the SDK stream (bypassing
  the proxy's `__next__`) is now recorded as an early close rather than `llm.error`. The
  instrumented path for streamed chunks is `__next__`, so this is judged rare.
- The caller's exception type is not recorded on the `llm.after`; the agent's own span or
  tool event is where that failure belongs.
