# Overview: round durations before picking the unit

Date: 2026-12-23 · Scope: `backend/overview.py` (`format_duration`) · Status: proposed

## Problem

`format_duration` renders the TIME and AGE columns of `python -m backend.overview` and the
`headline` returned by `GET /api/overview`. It chose the unit from the raw value and rounded
afterwards, so values just under a boundary printed in the smaller unit:

- 0.9996 s printed `1000ms` instead of `1.0s`;
- 59.96 s printed `60.0s` instead of `1m 00s`.

A negative value printed with a minus sign. AGE is `now - started_at`, and `started_at` comes
from the captured events, which can be stamped by another machine (coding-agent log imports,
OTLP spans, external ingest from a host whose clock runs ahead). A session stamped one hour
ahead showed an AGE of `-3600000ms`, ten characters in a seven-character column, which
pushed the rest of the row out of line. NaN or infinity raised from `int(round(...))`.

## Change

- Round to whole milliseconds first; below 1000 ms print milliseconds.
- Otherwise round to tenths of a second; below 60.0 print seconds.
- Otherwise the existing minutes/hours branches (they already rounded first).
- Clamp negative values to 0 (`0ms`); return `-` for `None`, booleans and non-finite numbers.

Every value that was not at a unit boundary formats exactly as before, so existing reports and
the `test_overview.py` cases are unchanged.

## Trade-offs and assumptions

- A session stamped ahead of this clock shows AGE `0ms` rather than a negative number. That
  hides the size of the skew; the raw `started_at` is still in the JSON output for anyone who
  needs it. Showing `-` was the alternative, but `-` already means "no timestamps".
- The hours branch still drops leftover seconds (`3689 s` reads `1h 01m`), as before.
- No ADR: a local formatting rule, easy to reverse.

## Follow-ups

- The frontend formats durations separately (`frontend/src/advisorView.js`, `flame.js`); open
  PRs already address their boundaries.
