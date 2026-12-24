# Static growth goes to the task it names

Date: 2026-12-24
Status: implemented
Code: `backend/perf/impact.py` (`score_edits`)

## Problem

`build.metrics` events report cheap static measurements (binary size, stack,
register spills) and may name the runtime `task` they belong to. `score_edits`
attributed a reading to the named task only when an edit already mapped to
that task. When the named task had no edits, the reading fell through to the
"no task" branch and was added to **every** edited task.

Effect: an agent that edits `src/brake/` while the perception binary grows 10%
got a `static_growth` flag and a higher score on `brake`; `percep` was never
an affected task, so the HIL plan targeted brake scenarios and skipped the
perception ones. A `task` that was not a string (for example a list) also
crashed the check with `TypeError: unhashable type`.

## Decision

- A reading whose `task` names a task in the perf manifest counts for that
  task only. If no edit maps to it, the task is added to the impact result
  with no paths or edit seqs, its own scenarios and headroom, so the HIL plan
  routes it. Shared code outside a task's `paths` (headers, libraries) can
  still grow that task's binary, and the measurement is the evidence.
- A reading with no `task`, or a `task` the manifest does not know (or that is
  not a string), cannot be placed and keeps the old behaviour: it counts for
  every edited task.
- With no non-test edit at all nothing is scored, as before.

## Alternatives

- Drop a reading whose named task has no edits. Smaller change, but it hides a
  measured regression signal from HIL routing.
- Treat an unknown task name as an error. Rejected: scores are predictions
  that route work, and harnesses may use names the manifest lacks.

## Trade-offs

- A static-only task can raise the session tier (weight up to 0.6), so a
  session may now need more HIL than before. That is the intended direction.
- Open PR #51 adds a `higher_is_better` argument to `headroom()`; the new call
  for static-only tasks uses the two-argument form and should take the same
  argument once #51 lands.
