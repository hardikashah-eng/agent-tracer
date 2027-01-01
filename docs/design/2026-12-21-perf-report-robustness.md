# PERF-002 report: worst-run direction and profile-diff deltas

Date: 2026-12-21. Status: proposed.

## Problem

Three defects in how the HIL perf gate turns measurements into a verdict and a message:

1. **Wrong worst run for higher-is-better peaks.** `stats.budget_value` checks metrics named
   `peak*`, `max*`, `*misses` or `*stack*` against their budget using the worst run, and always
   took `max(samples)`. For a metric listed in `higher_is_better` (for example `peak_fps` with a
   floor of 25), the worst run is the *lowest* one. One run at 20 fps out of five passed the
   floor because the gate looked at the fastest run. That is a missed blocker.
2. **Crash on a profile-diff entry without a numeric `delta_pct`.** The PERF-002 "top movers"
   hint formatted `d.get('delta_pct')` with `:+.1f`, so a runner that left the field out (or
   sent `null`) raised `TypeError` and the whole `check_session` failed. The same pattern
   crashed `hil/core._finish` while it wrote `profile.txt`, so the job result was never
   recorded. A delta sent as text (`"12.5"`) crashed `perf/suggest.py` at the `> 2` comparison.
   The runner spec in `docs/HIL_RUNNER_MCP.md` shows `delta_pct` as a number but nothing
   validates it, and these values come from an external HIL farm.
3. **Unit mismatch in the inconclusive message.** It printed the threshold as a raw fraction
   (`0.03`), while the regressed message prints `3%`.

## Goal

The budget check uses the run that is actually worst for the metric's direction; malformed
profile-diff entries never take down the check, the HIL loop or suggestions; both PERF-002
messages print the threshold the same way.

## Design

- `budget_value(metric, samples, *, higher_is_better=False)`: for worst-case metrics it returns
  `min(samples)` when `higher_is_better`, else `max(samples)`. The mean path is unchanged.
  `check_session` passes the manifest's direction, the same flag it already uses for `compare`
  and the budget comparison.
- `stats.mover_delta(entry)` returns `delta_pct` as a finite float (accepting numeric text) or
  `None`; `stats.format_mover_delta(entry)` returns `+1.2%` or `n/a`. `perf/check.py`,
  `perf/suggest.py` and `hil/core.py` use them for sorting, thresholds and formatting. Entries
  without a usable delta sort last and print `n/a` instead of being dropped, so the function
  name still shows.
- The inconclusive message reuses the regressed message's `scale`/`unit` (percent, or absolute
  when the baseline mean is zero), now computed once per metric.

## Alternatives considered

- **Validate `hil.result` payloads and reject bad entries.** Stricter, but turns a cosmetic
  field into a reason to lose a whole HIL result. Rejected for now; a schema check can be added
  at the runner boundary later.
- **Drop entries without a delta.** Hides which function the runner flagged. Rejected.
- **Infer direction from the metric name** inside `budget_value`. Duplicates the manifest's
  `higher_is_better`, which is already the source of truth. Rejected.

## Testing

- `tests/test_perf_report_robustness.py`: `budget_value` per direction; a slow `peak_fps` run
  breaks its floor end to end; missing, text and non-numeric deltas in the hint; helper edge
  cases (bool, NaN, inf, list); the inconclusive message prints `3%`; suggestions with text and
  missing deltas.
- `tests/test_hil.py::test_profile_diff_without_delta_pct_still_finishes_the_job`: a mock runner
  result with no deltas still finishes the job and writes `profile.txt`.
- All of these except the `fast_peak_fps` control fail on `main`.

## Risks

- Manifests with a `peak*`/`max*` metric in `higher_is_better` now get stricter budget checks:
  a single slow run can break the floor. That is the intended correction, and the docs already
  say peaks use the worst run.
- `delta_pct` sent as numeric text is now accepted where it used to crash; anything else shows
  as `n/a`.

## Trade-offs and assumptions

- Assumes `higher_is_better` in the manifest is the authority for direction (it already is for
  `compare` and for the budget comparison).
- `budget_value`'s new parameter is keyword-only and defaults to the old behaviour, so outside
  callers are unaffected.
- Non-dict profile-diff entries are still not handled; that is a separate input-validation gap.

## Follow-ups

- Validate `hil.result` payloads (types of `metrics`, `profile_diff`) at the runner boundary.
- The inconclusive message does not show the measured interval; adding it would help reviewers.
