# Safety gate: write -o reports into new directories without hiding the verdict

Date: 2026-12-22 · Status: proposed · Scope: `backend/safety/__main__.py`

## Problem

`python -m backend.safety ... -o reports/safety.md` wrote the report with an unguarded
`Path(args.output).write_text(...)`. When the parent directory did not exist (common in CI, where
`reports/` is created on demand) the write raised `FileNotFoundError` *after* the gate had run. The
traceback made Python exit 1, which is the documented "gate failed" code, so a passing ISO 26262
evidence check showed up in CI as a failed one, and the verdict was never printed.

## Change

- Create missing parent directories of `-o` before writing.
- If the write still fails (`OSError`: a directory in the way, no permission, full disk), print
  `error: cannot write report to <path>: ...` and `verdict <verdict> (report not written)` to stderr.
- Exit code: the gate's own code wins when it is 1 (verdict `fail`, or `pending_review` with
  `--require-review`); a passing gate whose report could not be written exits 2 ("bad input /
  could not complete"), never 0 and never 1.

This follows the same pattern as the open perf-gate change for `backend/perf/__main__.py`
(PR #130), but keeps its own small helper so the two changes stay independent and merge in any order.

## Trade-offs and assumptions

- Creating directories is a side effect a user might not expect; it matches what most CLI `-o`
  options do and what CI scripts assume. `mkdir -p` semantics only; no permission changes.
- Exit 2 for "passed but not written" reuses the existing "could not complete" code instead of a new
  one, so existing CI scripts that treat non-zero as failure keep working.
- The helper is duplicated rather than shared with the perf CLI to avoid a new shared module that
  both open changes would need; a later cleanup can fold the CLIs' report writing into one helper.

## Follow-ups

The same unguarded `-o` write exists in `advisor/__main__.py`, `evidence/__main__.py`, `usage.py`,
`labels.py`, `otlp_export.py` and `safety/requirements.py`; those files are all touched by other open
PRs today, so they are left for later changes.
