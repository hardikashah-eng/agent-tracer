# PERF-006: extra scenarios no longer hide a reduced HIL scope

Date: 2026-12-24 · Scope: `backend/perf/check.py` (PERF-006 "Reduced HIL scope without a recorded rationale") · Status: proposed

## Problem

PERF-006 warns when HIL runs cover fewer scenarios than the perf manifest lists and no
`hil.plan` event records why. It compared the sets with a proper-subset test:
`covered < total`. That test is false as soon as `covered` holds any scenario that is
not in the manifest, for example a rig's own `boot_check`, a renamed scenario, or one
from a newer manifest. Then a run that skipped a manifest scenario raised no warning,
and in `--strict` mode the gate passed when it should have failed.

With manifest scenarios `smoke, b1, b2, p1`:

| Scenarios in hil.result | Before | After |
|---|---|---|
| `smoke, b1, b2` | warning, "3 of 4 scenarios ran" | same |
| `smoke, b1, b2, boot_check` | no warning (strict gate passes) | warning, "3 of 4 scenarios ran" (strict gate fails) |
| `smoke, b1, b2, p1, boot_check` | no warning | no warning |

The count in the message also counted extras, so it could read "4 of 4 scenarios ran"
while one was skipped.

## Change

Count only manifest scenarios: `ran = covered & total`, warn when `ran != total`, and
report `len(ran)` in the message. Everything else in PERF-006 (affected-task coverage,
smoke set, repetitions) is unchanged.

## Trade-offs and assumptions

- Scenario names are compared exactly, as the rest of PERF-006 already does. A rig that
  reports a manifest scenario under another spelling now gets the warning, which is the
  safe side for a gate.
- Extra scenarios are neither rewarded nor flagged. Flagging unknown scenarios could be
  useful (a stale manifest), but it is a separate rule and would add noise.
- `total` empty (no scenarios in the manifest) still raises nothing, as before.

## Follow-ups

- PERF-003 builds its message with `str.capitalize()`, which lowercases everything after
  the first letter, so hardware names and build ids in the message are lowercased
  (`Orin-X` reads `orin-x`, `RC1` reads `rc1`).
