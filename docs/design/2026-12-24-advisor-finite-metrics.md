# Harness Advisor: treat negative, NaN and infinite figures as missing

Date: 2026-12-24 · Scope: `backend/advisor/model.py` (`_num`) · Status: proposed

## Problem

`_num` picks the first numeric value among a payload's aliases for `duration_ms`,
`upstream_ms`, `result_tokens`, `used_ratio` and the token-usage fields. It accepted any
`int`/`float`, so a corrupt figure (clock skew, a broken exporter, `NaN` or `Infinity`,
which Python's `json` module accepts on ingest) flowed straight into the advisor:

- `duration_ms: -5000` gave `summary.latency_ms.tool_upstream_ms = -4980`, a negative
  per-tool `avg_duration_ms` and an inflated `harness_ms`.
- `input_tokens: -50000` gave `summary.total_input_tokens = -49000` and a negative
  `tool_definitions` token budget.
- `duration_ms: NaN` or `Infinity` put `NaN`/`Infinity` into `tools[].avg_duration_ms`,
  session latency and the timeline, so the report is not valid JSON
  (`json.dumps(..., allow_nan=False)` raises, as a strict JSON response does).

## Change

`_num` now skips a value that is negative, `NaN` or infinite and tries the next alias,
the same rule `backend/usage.py` already applies to provider usage. A skipped
`duration_ms` falls back to the event-timestamp difference that `build_trace` already
computes when no duration is reported. Huge integers are accepted without calling
`math.isfinite` (which raises `OverflowError` on them).

## Trade-offs and assumptions

- A negative or non-finite figure is assumed to be corrupt, never meaningful; every field
  read through `_num` is a duration, a count or a ratio, none of which can be negative.
- Dropping the value (rather than clamping to 0) keeps the "reported vs estimated" flags
  honest: a dropped `result_tokens` falls back to the chars/4 estimate and is flagged as
  estimated; a dropped `used_ratio` falls back to the lexical estimate.
- The edit is confined to `_num` so it stays clear of the open PRs that edit
  `build_trace` (#57, #85, #152).

## Limits / follow-ups

- `used_ratio` above 1 is still accepted as reported; the LLM judge clamps to 0..1 but
  reported ratios are not clamped.
- The timestamp fallback (`(e.ts - before.ts) * 1000`) still accepts an infinite `ts`.
- `backend/usage.py`'s `_num` calls `math.isfinite` on ints and raises `OverflowError` for
  integers too large for a float.
