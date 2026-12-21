# Importer timestamps without an offset are UTC

Date: 2026-12-21 · Status: proposed · Scope: `backend/importers/common.py` (`parse_ts`)

## Problem

`parse_ts` turned an ISO 8601 string into epoch seconds with
`datetime.fromisoformat(value).timestamp()`. For a string with no UTC offset
(`2026-12-01T10:00:00`), `timestamp()` reads the naive datetime as the **importing
machine's local time**. The same log therefore imported with different event times on a
laptop in UTC+8 and a CI runner in UTC (eight hours apart), which shifts session start times,
period bucketing and any comparison across sessions imported on different machines. A log
that mixes `...Z` and naive lines (hand-edited, converted, or written by a wrapper) could
also put events out of order and stretch a session by hours.

Separately, CI runs Python 3.10 and 3.13. Python 3.10's `fromisoformat` accepts only 3 or 6
fractional digits and only `±hh:mm` offsets, while 3.11+ accepts any digit count and
`±hhmm`. A nanosecond timestamp (`...00.123456789Z`) parsed on 3.13 and silently became
`None` on 3.10, so the event lost its time.

Claude Code and Codex CLI write `...Z` timestamps today (see the fixtures), so neither
current format hits the naive case; the docstring promised "with or without Z" and the Gemini
and Cursor importers in PR #40 also go through `parse_ts`.

## Decision

- A timestamp with no offset is read as **UTC**. Agent CLIs log in UTC; local time is the one
  reading that is guaranteed to differ between machines.
- Before parsing, normalise: trailing `Z`/`z` to `+00:00`; fractional seconds (`.` or `,`) to
  exactly six digits (extra digits are cut, not rounded); `±hhmm` to `±hh:mm`.
- Explicit offsets are honoured as before. Invalid strings still return `None`, and
  `OverflowError` is caught alongside `ValueError`.

## Alternatives considered

- **Local time, documented.** Keeps the old numbers for anyone who relied on them, but the
  result still depends on where the import runs. Rejected.
- **Reject naive timestamps (`None`).** Safe, but drops timing from otherwise good logs and
  makes events fall back to file order. Rejected.
- **A per-import `--assume-tz` flag.** Useful later if a tool is found that logs local time;
  not needed for any format the repo imports today.

## Trade-offs

- A log really written in local time without an offset is now off by the writer's UTC offset
  (consistently, on every machine), where before it was right only on a machine in the same
  zone as the writer.
- Sessions already imported from naive logs on a non-UTC machine keep their old times until
  they are re-imported.

## Tests

`tests/test_importer_timestamps.py` sets `TZ` to UTC+8 and UTC−5 with `time.tzset()` (restored
after each test; skipped where `tzset` does not exist) and checks `parse_ts`, the Claude Code
and Codex fixtures rewritten without `Z`, and a Codex log mixing both forms. Ten of its
thirteen cases fail on `main`; the fraction-digit case fails on `main` only under Python 3.10.
