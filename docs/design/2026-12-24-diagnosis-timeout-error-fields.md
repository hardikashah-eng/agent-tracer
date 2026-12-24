# Diagnosis: decide "Timeout observed" from error fields only

Date: 2026-12-24 · Scope: `backend/diagnosis.py` (`diagnose`, timeout split) · Status: proposed

## Problem

`diagnose` first picks the failed events by their explicit error fields (`error`,
`exception`, `status`, `success`, an `.error`/`.failed` kind). It then splits them into
"Timeout observed" and "Execution failure observed" by running
`timeout|timed out|deadline` over `json.dumps` of the whole payload. That search also
reads quoted content and key names:

- Claude Code and Codex imports keep the first 2000 characters of a failed tool's output
  in `result` and the first 500 in `error`; a "timeout" between characters 500 and 2000
  turns an ordinary failure into a timeout.
- `arguments` (for example a shell tool's `timeout` argument), `state` or a task text
  that mentions a deadline do the same.
- A key such as `timeout_ms` matches even though its value says nothing about failure.

The result is a priority-1 "Timeout observed" hypothesis whose next checks send people
to dependency latency and timeout budgets for what was, say, an assertion failure. The
module's own comment and `test_no_signal_and_no_false_timeout_from_quoted_content`
already state the intent: quoted text is not an error signal.

## Change

The timeout search reads only what an event states about its own failure: the payload's
`error`, `exception`, `error_type`, `error_message`, `reason` and `status` values, plus
the event-level `error` object that the tracer and the importers attach
(`{type, message, retryable}`). Results, arguments, state, content and key names are no
longer searched. Which events count as failures is unchanged.

The event-level `error` is new input: an event whose payload has no error text but whose
`error.type` is `TimeoutError` is now a timeout instead of a generic failure.

## Trade-offs and assumptions

- A failure that names its timeout only in a non-standard field (say
  `{"success": false, "detail": "deadline exceeded"}`) is now an execution failure,
  not a timeout. It is still reported, at the same priority 1; the fix to such a
  producer is to put the message in `error` or `reason`.
- `reason` and `status` are included because harnesses use them for a failure's cause
  (`"status": "timed_out"`); `message` is not, since in an LLM event it can be model text.
- An `error` field that is itself a long tool output (the importers' 500-character
  preview) is still searched whole; it is the stated error, even when a test name such
  as `test_connect_timeout` is what matched. Narrowing further would need per-source
  parsing of tool output, which this rule engine avoids.
- No change to finding ids, titles, ordering or the response shape.

## Limits and follow-ups

- HTTP 408 and 504 (`status_code`) could count as timeouts even without the word; left
  out to keep this a false-positive fix only.
- The OTLP importer records error spans without their status message, so their
  timeouts stay unclassified; separate change.
