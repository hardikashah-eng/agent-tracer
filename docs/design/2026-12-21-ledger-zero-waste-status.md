# Savings ledger status for findings without token waste

Date: 2026-12-21 · Status: proposed · Area: Harness Advisor savings ledger (`backend/advisor/ledger.py`)

## Problem

`evaluate_entry` marks an applied recommendation `realized` only when the finding share at least
halved **and** the measured token waste fell by at least half (`waste_drop >= 0.5 * (base waste or
expected or 1)`). Three detectors never record token waste per session: `protocol_overhead`
(saves milliseconds), `high_error_rate` and `tool_selection` (save failed turns). Their baseline
waste is 0, so the waste test compares `0 >= 0.5 * (expected or 1)` and can never pass.

Reproduced on main: a `protocol_overhead` fix that removed the finding from every later session
(share 1.0 → 0.0) and cut wall time by 45% was reported `partial` with "the finding still recurs";
with wall time unchanged it was reported `no_effect`, "No measurable change in the finding". A
`high_error_rate` fix that took failures from 1 to 0 per session was also only `partial`.

## Change

- If the baseline measured token waste, the rule is unchanged (waste at least halved).
- If it measured none, the waste test becomes: the finding appeared in the baseline and the
  recommendation's primary metric (`wall_ms`, `tool_failures`) did not rise. The finding-share test
  still has to pass, and the regression check (primary metric up more than 10%) still runs first.
- `partial` also covers a finding share that fell, so `no_effect` no longer contradicts its own text.
- `docs/HARNESS_ADVISOR.md` status table updated.

The old `or expected or 1` fallback only mattered when baseline waste was 0, where the waste drop
is at most 0 and the test could never pass; removing it changes no token-waste outcome.

## Trade-offs and assumptions

- "Primary metric no worse" is weaker than "halved": wall time and failure counts include work the
  recommendation does not touch, so halving them would be the wrong bar. The finding share halving
  carries the main signal.
- A finding absent from the baseline window (share 0) is never `realized`, as before.
- More entries can now land in `partial` instead of `no_effect` when only the finding share moved;
  that is what the `partial` text already describes.
- Token totals (`cumulative_tokens_saved`) stay 0 for these detectors; their saving is in time or
  failures, which the ledger reports through `primary_metric_change`.

## Tests

`tests/test_ledger_status.py` (no FastAPI): protocol_overhead and high_error_rate fixes are
`realized`; a finding that stopped in most sessions is not `no_effect`; a zero-waste finding absent
from the baseline is not `realized`; token-waste findings keep the halving rule. The first three
fail on main.
