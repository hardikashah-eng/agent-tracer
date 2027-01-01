# Demo agent: attribute each prompt message to its own source

Date: 2026-12-24 · Scope: `backend/agent.py` (`example_agent`) · Status: proposed

## Problem

The built-in demo agent (the **New run** button in the main UI and **+ Demo** in the
sidecar) captures a `context.snapshot` before each reasoner call with
`snapshot_context(..., provenance=tool)`. `snapshot_context` uses `provenance` as the
default `source` and `source_id` of every message that does not name one, so the system
prompt, the user's task and every assistant turn were stamped with the tool that had
just run. In the last snapshot of a run:

| Message | Before | After |
| --- | --- | --- |
| `system-0` (system prompt) | `run_tests` | none |
| `user-0` (task) | `run_tests` | none |
| `assistant-plan` | `run_tests` | none |
| `tool-0` / `tool-1` / `tool-2` | `list_files` / `write_file` / `run_tests` | unchanged |

The same system prompt therefore changed source from snapshot to snapshot (`list_files`,
then `write_file`, then `run_tests`). Every view that reads `source` showed it: the Context
Evolution Explorer ("Source: run_tests" under the system prompt), the provenance panel,
the span drawer's **Goal & provenance** table and its **Tokens & cost** "context
contribution" list, which credited the tool with the whole prompt. The diagnosis rule
"Tool result lacks prompt attribution" matches any message whose `source` equals the tool
name, so the stamped system prompt would also have hidden a dropped tool result.

## Change

The demo no longer passes `provenance`. Each tool message already carries
`'source': tool`, so tool results keep their attribution; messages with no source are
shown by their message id, as they already are in the first (`planner`) snapshot.

`snapshot_context` itself is unchanged: its `provenance` argument keeps meaning "default
source for messages that name none" for any caller that relies on it.

## Trade-offs and assumptions

- Fixing the call site rather than `snapshot_context` keeps the public helper's behaviour
  stable. The alternative (apply `provenance` only to tool-role messages) changes a
  documented-by-use API with no evidence of what external callers expect.
- System, user and assistant messages now have `source: null` instead of a tool name.
  The UI already falls back to the message id, and no analysis treats a null source on a
  non-tool message as a finding (checked: efficiency, diagnosis, advisor decomposition
  give the same results for a demo run before and after).
- Only new demo runs change; traces already recorded keep the stamped sources.

## Follow-ups

- Document `snapshot_context(provenance=...)` in its docstring and README as a
  snapshot-wide default that applies to every message without its own `source`, so
  integrators do not repeat the demo's mistake (left out here to stay clear of the open
  change to the same lines of `backend/context.py`).
