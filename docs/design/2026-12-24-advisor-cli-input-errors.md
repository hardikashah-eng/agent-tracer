# Advisor CLI: clean errors for bad input files and arguments

Date: 2026-12-24 · Scope: `backend/advisor/__main__.py` · Status: proposed

## Problem

`python -m backend.advisor` crashed with a Python traceback (exit 1) on ordinary
input mistakes:

- `--scope team` (no `=`) with `--apply`: `ValueError: dictionary update sequence element #0 has length 1`
- a session file, `--catalog`, `--config` or `--evaluate-plan` that is missing, a
  directory, unreadable or not UTF-8: `FileNotFoundError`, `IsADirectoryError`, `UnicodeDecodeError`
- any of those files, or `--ledger`, holding invalid JSON: `JSONDecodeError`
- the wrong shape: a session file that is `42` (`ValueError` from `load_sessions`), a
  non-object with `--otel` or a list `--catalog` (`AttributeError`), a list or unknown
  key in `--config` (`TypeError`), a `--ledger` that is an object (`TypeError`)
- `-o` into a directory that does not exist: `FileNotFoundError` after the whole analysis ran

A missing or broken `--evaluate-plan` file was only read after the analysis, so with
`--judge` the LLM calls were already spent before the crash.

## Change

- `--scope` gets an argparse `type=` check: it must be `KEY=VALUE` with a non-empty
  key. The value is returned unchanged, so `a=b=c` and `x=` behave exactly as before.
- `_load_json(path, what, expect)` reads every JSON file named on the command line and
  turns the failure into one line, `python -m backend.advisor: error: <option> <path>: <reason>`,
  exit 2 (the code argparse uses for usage errors). `expect` checks the top-level type.
- Session files also go through `load_sessions` (or must be an object for OTLP) so a
  wrong shape is reported by file name.
- `--config` rejects unknown setting names (listing the valid ones) and non-numeric
  values; integer settings reject strings, booleans and fractional numbers.
- `--evaluate-plan` is loaded and checked for the fields `evaluate_plan` reads
  (`experiment_id`, `primary_metric.name`, `primary_metric.expected_delta_per_task`,
  `design.pairs_required`) before the analysis runs.
- An existing `--ledger` must be a JSON array; a missing one is still a new, empty ledger.
- A failed `-o` write is reported as an error instead of a traceback.

Successful runs are unchanged: md, json and html reports, `--evaluate-plan` output and
`--apply` ledger entries are byte-for-byte identical to main on the synthetic demo sessions.

## Trade-offs and assumptions

- Content errors print one `error:` line without the usage text; argparse still prints
  usage for argument errors such as `--scope`. Usage is noise when the problem is a file's contents.
- `_fail` raises `SystemExit(2)` from inside `_read_sessions` rather than returning an
  error, so `main`'s call site (changed by open PR #119) and the session loop (changed by
  open PR #73) stay untouched. The one session-loading line changed sits three lines away
  from #73's edits; `git merge-tree` merges both cleanly.
- `load_sessions` runs twice per non-OTLP session file (once to validate). It only
  filters the top-level list, so the cost is negligible next to JSON parsing.
- `--config` integer settings reject `2.0`; every documented default is a plain integer.
- The ledger file is read once more for validation; ledgers are small.
- Malformed spans inside a valid OTLP object and malformed events inside a session are
  not validated here; that belongs to `otel.py` / `model.py`, which several open PRs edit.

## Follow-ups

- `--apply` with an unknown recommendation id prints the `KeyError` repr (quoted) and
  exits 1; a plain message would read better.
- `backend/safety/__main__.py` already prints an `Error:` line for these files; the two
  CLIs could share one loader.
