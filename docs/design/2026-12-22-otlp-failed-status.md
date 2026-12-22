# OTLP import: keep a failed agent run failed

**Date:** 2026-12-22 · **Status:** implemented · **Area:** `backend/tracer.py` (`Tracer.import_timelines`)

## Problem

`POST /api/external/otlp` parses a batch with `backend.otlp.parse_otlp`, which already turns a span
with `status.code` 2 (`STATUS_CODE_ERROR`) into a `<kind>.error` event, so a failed top-level
`invoke_agent` span arrives as `agent.error`. `Tracer.import_timelines` then ignored it: a session
was `interrupted` when some span had no end, and `completed` otherwise.

So a failed run came back as **completed**. That includes our own export: `backend.otlp_export`
writes a failed session's root span with `STATUS_CODE_ERROR`, and importing that file again gave a
completed session. Every status consumer then counted the failure as a success:

- `overview` / `GET /api/overview`: "Completed after 300ms … 2 errors", and `--status failed` missed it;
- the Harness Advisor's `session_success` (verification guardrails and the ledger) read it as `True`;
- `infrastructure.correlate` left it out of cohort failure rates.

A live run does not have this problem: `Tracer.emit` sets `status = 'failed'` when it records
`agent.error` or `agent.failed`.

## Change

`import_timelines` now takes the status from `timeline_status(events)`:

| Timeline | Status |
|---|---|
| a top-level `agent.error` | `failed` |
| otherwise any `*.incomplete` | `interrupted` (as before) |
| otherwise | `completed` (as before) |

"Top-level" means the event's `parent_call_id` is not the `call_id` of another span in the same
timeline: the root agent, or an agent whose parent was not in the batch.

## Trade-offs and assumptions

- **Only top-level agent spans decide failure.** A failed tool call, model call or sub-agent inside a
  run whose root agent ended OK is an error *inside* a completed run (a retry may have recovered).
  Calling those runs failed would turn most real traces red. The errors still show in the event list
  and error counts.
- **Failed wins over interrupted.** A root agent that ended with an error has ended; a child it left
  open is part of that failure, so the session is `failed`, not `interrupted`.
- **Traces with no agent span** (only `chat` / `execute_tool` spans) keep the old rule: nothing says
  whether the run as a whole failed, so they stay `completed` or `interrupted`.
- Sessions imported before this change keep their stored status; re-import the batch to correct one.

## Not changed / follow-ups

- Open PR #42 (`/v1/traces` receiver) adds `Tracer.import_traces` with the same old status rule; it can
  call `timeline_status(s.events)` once both land.
- `backend.advisor.otel.spans_to_sessions` (advisor CLI input) does not read agent spans at all, so
  advisor runs on raw OTLP files have no session status; separate change.
