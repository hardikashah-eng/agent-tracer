# Advisor CLI: one session id per input session

Date: 2026-12-21 · Scope: `backend/advisor/__main__.py` (`_read_sessions`)

## Problem

`python -m backend.advisor a.json b.json c.json` accepts files that hold a bare list of events.
`load_sessions` names such a list `session`, and the CLI only filled in the file name when the id
was missing, so it never did. Every bare-list file became a session called `session`.

The advisor keys per-session work by id, so the collision showed up in the report:

- recommendations counted affected sessions by distinct id: a duplicate fetch in all three runs
  read "Affects 1/3 sessions";
- `session_metrics` built one waste row per id and gave every run that merged row, so each run
  carried the waste of all of them (3,015 tokens per run instead of 1,005 in the reproduction);
- verification plans and the savings ledger read those per-session rows, so their baselines were
  inflated too.

Sessions without an id inside one file (`{"sessions": [{events}, {events}]}`) all got the same
file stem, with the same effect.

## Change

- A bare event list takes its file's stem as id (`run-a.json` → `run-a`).
- A session with no id takes the stem, or `stem-1`, `stem-2`… when its file holds several.
- After all inputs (files, OTLP exports and `--db`) are read, an id that repeats gets a `#2`, `#3`…
  suffix, so two exports that both say `"id": "nightly"` stay two sessions.

Explicit, unique ids are left alone.

## Trade-offs and assumptions

- The fix lives in the CLI rather than in `load_sessions` (`model.py`), which other open work
  edits; library callers of `analyze_sessions` already fall back to the list index for ids.
- Renaming a repeated explicit id changes what the report shows for the second copy. The
  alternative, merging them, is what produced wrong counts; dropping one would lose data.
- The `#n` suffix is display-only. Ledger scopes match session metadata, not ids, so ledger
  entries are not affected.

## Tests

`tests/test_advisor_cli_session_ids.py` (no FastAPI imports) runs the CLI on three bare-list files,
on one file with two id-less sessions, and on two files with the same explicit id. All three fail
on `main` and pass with the change.
