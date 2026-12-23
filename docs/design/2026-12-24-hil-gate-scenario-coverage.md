# HIL gate: a pass clears only the scenarios it ran

Date: 2026-12-24 · Scope: `backend/hil/core.py` (`run`, `gate`, new `_covers`) · Status: proposed

## Problem

The build id is the tree hash of the working tree, and `.hil/` is left out of it. The
calibration ledger (`.hil/calibration.json` in both example configs) is rewritten after
every finished job, and it scales pattern weights by up to 1.5x. So the same content can
get a bigger plan later: a pattern that regressed on another build raises the score of
this build from medium (smoke + affected tasks) to high (the full suite).

`gate()` checked "any passing job for this build" before anything else. Its own
scenario-coverage filter only ran further down, so a pass on the old, narrower plan
cleared the Stop and push hooks for scenarios that were never run. `run()` had the same
shortcut, so `hil run` reported a reused pass instead of measuring the missing scenarios.
Fixing only `gate()` would have trapped the agent: the gate would ask for `hil run`, and
`hil run` would keep reusing the narrow pass.

Reproduced on main with the mock farm: change with `cudaDeviceSynchronize()` in a brake
task, plan `smoke, b1, b2`, pass; then the ledger confirms `host_device_sync`; the plan
for the same build id becomes the full suite (`+ s1, s2`), and `gate()` still says
`satisfied: True` and `git push` goes through the pretool hook.

## Change

- `_covers(job, plan)`: the job's scenarios are a superset of the plan's.
- `run()` and `gate()` reuse a pass only when it covers the current plan. A plan that
  now asks for less (or no HIL) is still covered, so the documented "even if a
  recalibrated plan would now ask for less" reuse is kept.
- `run()` then misses the scope-keyed cache and submits the full plan, as for any new
  scope.
- When only a narrower pass exists, the gate's reason names the build, the narrower job
  and the scenarios it did not run, instead of "there is no result for this build".
- The second "any pass among covering jobs" check in `gate()` is now unreachable and was
  removed.

## Trade-offs and assumptions

- Coverage is by scenario set only, matching the filter `gate()` already used. A plan
  that keeps its scenarios but raises repetitions (medium 5 -> high 10) is still covered
  by the lower-repetition pass. Counting repetitions would re-run HIL more often for the
  same scenarios; left as a follow-up decision.
- One more rig job is spent when the plan grows. That is the point of the gate, and the
  job counts against `budget.jobs_per_session` like any other.
- A narrower *failed* job is still ignored by the gate, as before.
- Old `state.json` jobs always carry `plan` (every job `run()` creates has one), so no
  migration is needed.

## Tests

`tests/test_hil_gate_scope.py`: narrow pass does not clear a grown plan (gate and push
hook); `run()` submits the missing scope and the full pass then clears and is reused;
a wider pass still clears a shrunk plan. The first two fail on main.
