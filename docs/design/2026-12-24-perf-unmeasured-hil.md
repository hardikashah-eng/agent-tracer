# PERF gate: a HIL run that measured nothing no longer passes

Date: 2026-12-24 · Scope: `backend/perf/check.py` (`check_session`) · Status: proposed

## Problem

`check_session` treats any `hil.result` after the last edit, on a target rig, for the
final build, as valid HIL evidence. It then judges only the metrics that run carries.
Nothing checks that the run measured anything:

- `metrics: {}`, an empty task, empty sample lists, or main-only samples produce no
  finding. A high-impact change whose plan requires HIL gets **PASS**, and the HIL hook
  gate (`hil gate`) clears the push.
- A metric with candidate samples but no main samples (`compare` decides
  `no_baseline`) is dropped: no finding, and the Markdown table skips rows without a
  change. A 13% slowdown inside the budget reads as a clean pass.
- Samples reported only for an unaffected task leave the affected task unmeasured and
  still pass.

The rule pack's own limitation says "only HIL measurements pass or fail a change".

## Change

A new block after the PERF-002 loop, only when the plan requires HIL and at least one
run is valid:

- **PERF-001 blocker** "No HIL measurements for {task}" for each affected task with no
  candidate sample in any valid run.
- **PERF-001 blocker** "HIL result has no measurements" when no task maps to the
  change (full-suite paths) and no task has candidate samples.
- **PERF-002 warning** "{task} {metric} not compared with main" for `no_baseline`, and
  "{task} {metric} not measured on the candidate" for `no_data`, for tasks that are
  otherwise measured.

The block sits after the outputs-match check so it does not touch the PERF-002 loop
that open PR #52 edits.

## Trade-offs and assumptions

- A runner that reports metrics under task names other than the manifest's now fails
  the gate for the affected task. That is the intended reading: the gate verified
  nothing for that task. It is a behaviour change for such setups.
- One-sided metrics are warnings, like an inconclusive comparison, not blockers: the
  budget check still runs on candidate-only samples. `--strict` turns them into a fail.
- Nothing changes when the plan does not require HIL, so low-tier changes with an
  extra, partial run are not newly flagged (and do not fail under `--strict`).
- Reports and digests for complete runs are unchanged; the bundled demo report is
  byte-identical.

## Follow-ups

- The inconclusive message prints a fraction threshold ("0.03") and says the interval
  "straddles" it even with one sample; PR #52 already edits that line.
- `compare` raises on non-numeric samples (`None`, strings) from a runner.
