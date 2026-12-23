# Headroom for higher-is-better budgets (fps, throughput)

Date: 2026-12-21 · Area: `backend/perf` (HIL impact prediction)

## Problem

`backend.perf.manifest.headroom()` computes a task's remaining budget as
`1 - measured / budget` for every budget. That is right for ceilings (latency,
memory, deadline misses) but wrong for metrics listed in the manifest's
`higher_is_better` (default `fps`, `throughput`), whose budget is a floor: the
gate in `check.py` already treats them that way (`value < budget` is broken).

So for a task with `budgets: {"fps": 20}`:

| Baseline fps | Old headroom | Meaning |
|---|---|---|
| 30 (50% above the floor) | 0.0 | "no headroom": task is tight |
| 20 (at the floor) | 0.0 | tight |
| 15 (already below the floor) | 0.25 | "25% headroom" |

Effects: every task with an fps or throughput budget that is meeting it is
marked `tight`, gets the maximum headroom factor in its impact score (higher
tier, more HIL repetitions), and draws PERF-005 "no alternatives evaluated"
warnings; a task already below its floor looks roomier than one meeting it.

## Goal

Headroom means the same thing for floors and ceilings: how far the measured
value can move in the bad direction before it breaks the budget, as a share
of the room it has now.

## Design

- `headroom(task, profile, higher_is_better=())` takes the floor metrics.
  Ceiling: `max(0, 1 - value / budget)` (unchanged). Floor:
  `max(0, 1 - budget / value)`, i.e. the share of the measured value that can
  be lost before reaching the floor; 0 when `value <= 0`.
- `impact.score_edits` passes `manifest['higher_is_better']`, the same list
  `check.py` uses for comparisons and budgets.
- The smallest fraction across a task's budgets still wins.

## Alternatives

- `(value - budget) / budget` for floors: unbounded above 1 and not on the
  same "share of what is left" scale as ceilings; the score clamps at 1 anyway,
  but `tight` and the printed percentage would read oddly (e.g. 50% vs 33%).
- Infer direction from the budget vs measured values: guesswork; the manifest
  already says which metrics are higher-is-better.

## Testing

`tests/test_perf_headroom_floor.py` (no FastAPI needed): unit values for
roomy, at-floor, below-floor and zero fps; a mixed fps + latency task; the
default argument keeps ceiling-only behaviour; impact scoring (`tight`,
score order) and PERF-005 through `check_session`. Three of the four tests fail
on main and pass with the fix. Existing `tests/test_perf.py` and
`tests/test_suggest.py` use latency budgets only and are unaffected.

## Risks

Tasks with fps/throughput budgets that met them will now score lower and may
drop a tier (fewer pre-merge HIL repetitions or none). That is the intended
correction, but teams that tuned `tiers` around the old inflated scores may
see different plans.

## Trade-offs and assumptions

- Assumes the manifest's `higher_is_better` is the source of truth for budget
  direction (it already is for the gate).
- The new parameter defaults to empty so any outside caller keeps the old
  behaviour; only the in-repo caller passes the list.

## Follow-ups

- `stats.budget_value` takes the max for metrics named `peak*`/`max*`; for a
  higher-is-better metric with such a name the worst run is the min.
- PERF-002's "inconclusive" message prints the threshold as a raw fraction
  (`0.03`) while the regressed message prints a percent.
