# Sidecar: mark failed tool and model calls in the execution graph

Date: 2026-12-24 · Scope: `frontend/src/sidecar.jsx`, new `frontend/src/eventFailure.js` · Status: proposed

## Problem

The sidecar's execution graph colours a node red, adds a red left border and a warning
icon when the event is a failure. Its check was:

```js
isError = family === 'error' || e.kind.includes('failed')
```

No producer emits an `error.*` kind, and only `agent.failed` contains `failed`. Failed calls
are `tool.error` and `llm.error` (the tracer, `TelemetryClient.tool`, SDK autoinstrumentation,
the Claude Code and Codex importers and OTLP import all use them), plus `agent.error`. So in
the sidecar a failed tool or model call showed as an ordinary green or purple node, and a
session that ended in `agent.error` showed no failure at all. The flame chart (`flame.js`)
and the backend (`usage.py` `FAILED_KINDS`, `tracer.emit`'s `event.error`) already treat
`.error` and `.failed` as failures, so the two views disagreed about the same run.

## Change

- `eventFailure.js` exports `isFailureEvent(event)`: true when the kind's phase is `error`
  or `failed`, or its family is `error` (kept for compatibility with the old check).
  A missing or non-string kind is not a failure and does not throw.
- `sidecar.jsx` uses it for `isError`. Nothing else in the sidecar changes.

## Trade-offs and assumptions

- Failure is decided from the event kind only, like the backend and the flame chart. A
  `tool.after` whose payload says `success: false` stays unmarked, as it is elsewhere in
  the UI; changing that is a wider decision than this fix.
- `agent.cancelled` is not a failure, matching the backend's status mapping.
- The sidecar has no test renderer (no jsdom or React test library in the repo), so the
  regression test checks the helper and that the sidecar is wired to it by reading its
  source. That guard is textual: a refactor that renames the variable must update it.
- A small new module instead of a helper inside `sidecar.jsx`, so the rule can be unit
  tested and reused by the main debugger timeline later.

## Limits and follow-ups

- The main debugger's execution timeline (`main.jsx`) colours dots by family only and has
  no failure marker; it could use `isFailureEvent` too (not done here: an open PR edits
  that part of `main.jsx`).
