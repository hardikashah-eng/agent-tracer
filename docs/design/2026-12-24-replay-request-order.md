# Recorded replay: serve overlapping tool calls in request order

Date: 2026-12-24 · Scope: `backend/replay.py` (`records`) · Status: proposed

## Problem

`records()` turns a session's `tool.before` / `tool.after` (or `tool.error`) events into
the list of calls that `RecordedTools` serves during replay. It appended a call when the
call *finished*, so the list was in completion order. `RecordedTools.call` serves the
list strictly in order and checks each request's name and arguments against the next
entry.

With overlapping tools (A starts, B starts, B ends, A ends) the list read `[B, A]`. A
workflow under `replay_workflow` that asks for A first, exactly as the recorded agent
did, was blocked with "Tool name/arguments differ from recording; live fallback
prohibited", and one that asked for B first was accepted. Exported fixtures
(`export_fixture`) carried the same wrong order.

## Change

After pairing, `records()` sorts the calls by the sequence number of their
`tool.before` event (`source_seqs[0]`). Sequential calls keep their order (start order
equals completion order there); overlapping calls are now listed in the order the agent
asked for them, which is the order a replayed workflow makes its requests in, since
`RecordedTools.call` answers each request at once.

## Trade-offs and assumptions

- Assumes the replayed workflow issues requests in the recorded request order. A
  workflow that races concurrent requests in a different order than recorded is still
  blocked; that is the fail-closed behaviour replay already promised.
- Fixtures exported before this change keep their stored (completion) order; nothing
  rewrites them. Re-export a fixture recorded with overlapping tools to get the new order.
- `source_seqs` already requires `seq` on both events, so the sort adds no new
  requirement on imported sessions.
- Sorting runs before the "incomplete call" check; errors raised for bad input are
  unchanged.

## Tests

`tests/test_replay_request_order.py` (no FastAPI needed): overlapping and nested calls
come back in request order, a request-order workflow replays and a completion-order one
is blocked, sequential calls keep their order, and `export_fixture` lists calls in
request order. Five of its six tests fail on main.
