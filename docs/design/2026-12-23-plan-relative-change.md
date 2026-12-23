# Verification results with a zero baseline (2026-12-23)

## Problem

`evaluate_plan` (backend/advisor/verify.py) returns `relative_change: None` when the paired
baseline mean is 0, because a ratio against zero is undefined. That is a normal case: the
`failure_loop`, `high_error_rate` and `tool_selection` detectors verify against
`tool_failures`, and a paired run where the baseline arm had no failures gives a baseline mean of 0.

Two readers did not expect `None`:

- `_md_extras` in backend/advisor/report.py formatted it with `:+.0%`, so the Markdown report
  (`python -m backend.advisor --format md`) raised
  `TypeError: unsupported format string passed to NoneType.__format__` and produced nothing.
- The Plan view in frontend/src/AdvisorPanel.jsx showed `Math.round(null * 100)`, which is `0%`,
  next to a mean change that could be positive (a regression shown as "0%").

## Change

- report.py prints the signed percent when it is defined and `relative change n/a: baseline mean is 0` otherwise.
- advisorView.js gains `fmtRelChange(v)`, used by the Plan view; it returns the same wording for a
  non-finite value instead of `0%`.
- `evaluate_plan` is unchanged: `None` stays the API contract for an undefined ratio.

## Trade-offs

- The fix is at the readers, not the producer. Returning `0` or `inf` from the backend would be
  wrong in a different way, and changing the JSON shape would affect API clients.
- `fmtRelChange` sits at the end of advisorView.js and its test is a new file, to stay clear of
  the open formatter PR that edits `fmt`/`fmtMs` and advisorView.test.js.

## Tests

- tests/test_advisor_plan_relative_change.py: fails on main with the TypeError above.
- frontend/src/advisorPlanResult.test.js: fails on main (no helper; old code rendered `0%`).
