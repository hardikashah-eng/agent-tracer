# Keep usage for truncated and failed OpenAI Responses streams

Date: 2026-12-22

## Problem

`StreamState` in `backend/instrument/extract.py` took the final response of a streamed
OpenAI Responses API call only from a `response.completed` event. A Responses stream ends
with exactly one of three events, and each carries the whole final response with its usage:

- `response.completed`
- `response.incomplete` (for example when `max_output_tokens` is hit)
- `response.failed`

When the stream ended with either of the last two, the `llm.after` event held no usage, no
model, no response id and no finish reason. The usage report and the Harness Advisor then
counted zero tokens for exactly the calls that tend to be most expensive (truncated ones that
used up their output budget), and a failed response read as a successful call.

## Change

- Treat all three terminal events as the final response.
- Read the model from `response.created` / `response.in_progress`, so a stream the caller
  closes early still names the model.
- In the Responses extractor (streamed and not), record `incomplete_reason` for an
  `incomplete` response, and `success: false` plus the error message for a `failed` one,
  so `is_failure()` and the advisor see it. The SDK returns a failed response instead of
  raising, so nothing else marks it.

## Trade-offs

- A failed response stays an `llm.after` event (with `success: false`), not `llm.error`,
  because it carries usage and an id like any finished call; every reader already treats
  `success: false` as a failure.
- The stream-level `error` event (no response object) is not handled; the SDK raises for it.
