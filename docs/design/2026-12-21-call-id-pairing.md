# Pair tool and model end events by call_id, never with another call's start

## Problem

`backend/advisor/model.py` `build_trace` turns `*.before` / `*.after` (or `.error`, `.failed`)
events into `ToolCall` and `LLMCall` records. When an end event carried a `call_id` that matched
no open call, it fell back to the oldest open call of the same name, even when that open call
carried a different `call_id`. Example:

| seq | event | call_id |
|-----|-------|---------|
| 1 | `tool.before search` | `a` |
| 2 | `tool.after search` (start never captured) | `lost` |
| 3 | `tool.after search` | `a` |

On main, call `a` got the result, timing and ok/error state of event 2, and its real end (3) was
dropped because the stack was then empty. An orphan `tool.error` could mark a successful call as
failed; an orphan `llm.after` could give a model call another call's token usage.

Orphan ends happen when a capture starts mid-session, a buffer drops the start event, or an
importer keeps only part of a log.

## Change

For an end event with a `call_id`:

1. pair with the open call that has the same `call_id`;
2. otherwise pair with the oldest open call that has no `call_id` (some instrumentation only
   stamps the id on the end event);
3. otherwise treat the end as an orphan and skip it, as an end with no open calls already was.

An end event without a `call_id` keeps the old FIFO pairing with the oldest open call.

## What can change downstream

`build_trace` feeds the advisor (`analyze_sessions`: findings, harness recommendations, latency
and token budgets, failed-call counts) and the safety extractor (`backend/safety/extract.py`,
which reads `end_seq` and arguments to infer edits and verification runs). On traces with orphan
ends, these now use each call's own result, duration, error class and `end_seq`; orphan ends no
longer create a call. Traces where every end matches its start are unchanged.

## Trade-offs and assumptions

- Orphan ends are dropped, not reported. Counting them would be useful as a capture-quality
  signal, but it adds a field to `SessionTrace` and touches consumers; left as a follow-up.
- An end without a `call_id` still pairs FIFO, even with an open call that has an id. Changing
  that could break instrumentation that only stamps the id on the start event.
