# HIL perf gate: name samples that are not numbers instead of crashing

Date: 2026-12-24 · Scope: `backend/perf/check.py` (sample collection in `check_session`) · Status: proposed

## Problem

`check_session` copied each `hil.result` sample list as-is and `stats.compare` turned every
sample into a number with `float(x)`. A rig that reports `null` for a run that timed out, a word
such as `"timeout"`, or a metric in another shape raised `TypeError`, `ValueError` or
`AttributeError` from the check:

- `python -m backend.perf` printed a traceback instead of a report.
- `hil run` / `hil wait` raised inside `_finish` after writing `result.json`, so the job stayed
  pending and every later `hil run` or `hil status` re-polled it and raised again.
- `GET /api/sessions/{id}/perf` answered 500.

Two inputs did not raise and were worse:

- `NaN` made the candidate mean `NaN`; `NaN > budget` is false, so an over-budget metric passed.
- Numeric strings (`"7.1"`) passed `compare` but crashed `budget_value` (`fmean`/`max` on strings).

## Change

While collecting samples, `check_session` keeps finite numbers (numeric strings are converted,
as `compare` already accepted them) and sets the rest aside: `None`, text, `NaN`/`inf`, booleans,
nested lists or mappings, a single value where a list is expected, and task or metric entries that
are not mappings. Each task/metric with set-aside values gets one PERF-003 **blocker**,
"`<task> <metric>` has samples that are not numbers", listing up to three of the values, which side
(baseline/candidate/entry) they came from, and the `hil.result` event. The remaining numeric runs
are still compared and checked against the budget.

`None`, an empty list or an empty mapping still mean "not reported" and add no finding, as before.

## Trade-offs and assumptions

- **Blocker, not warning.** A run that did not produce a number is most often a run that timed out
  or crashed, which can be the worst run. Treating it as noise could pass a regression. A clean
  rerun clears it. Cost: a flaky rig that occasionally drops one sample now fails the gate.
- **Numeric strings are accepted.** `compare` accepted them before; rejecting them now would fail
  existing pipelines that serialise numbers as strings. Booleans are rejected even though
  `float(True)` works, since `true` is never a latency.
- **Filtering lives in `check.py`, not `stats.compare`.** `compare` and `budget_value` stay strict
  numeric helpers, and the finding can name the task and metric, which `compare` does not know.
  It also keeps this change away from the `stats.py` hunks of open PRs.
- The analysis rows keep their shape; the count of set-aside values is only in the finding.

## Limits and follow-ups

- `profile_diff` entries with a non-numeric `delta_pct` can still raise while formatting top movers;
  an open PR handles that separately.
- Direct callers of `backend.perf.compare` with bad samples still get the `float()` error.
