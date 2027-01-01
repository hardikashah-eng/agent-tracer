# Verification-plan evaluation: 422 for unusable plans, not 500

## Problem
`POST /api/advisor/verification/evaluate` checked only that `experiment_id` was text and that
`primary_metric` and `design` were objects. `evaluate_plan` then reads more than that, so a plan that
passed the check could still fail inside the route with a 500:

| Plan sent | What happened on main |
|---|---|
| `primary_metric` without `name`, or `design` without `pairs_required` | `KeyError` → 500 |
| `expected_delta_per_task` as text (`"12"`) | `TypeError` from `abs()` → 500 |
| `name` as a list | `TypeError` (unhashable) once tagged sessions exist → 500 |
| `pairs_required` as text | `TypeError` from `n < "five"` when the verdict is confirmed → 500 |
| `NaN` / `Infinity` in `expected_delta_per_task`, `pairs_required` or `recommendation_id` | copied into the result; Starlette renders with `allow_nan=False` → 500 |

Python's `json` (which Starlette uses for request bodies) accepts `NaN` and `Infinity`, so the last
row is reachable from any client that writes them, including Python's own `json.dumps` default.

## Change
- New `backend/plan_input.py` with `plan_problems(plan)`: the names of the fields `evaluate_plan`
  needs that are missing or invalid (`experiment_id` text; `recommendation_id` text or absent/null;
  `primary_metric.name` text; `primary_metric.expected_delta_per_task` and `design.pairs_required`
  finite numbers, not booleans).
- The route calls it and answers 422 with the field names:
  `Supply a plan produced by /api/advisor/verification (missing or invalid: …)`.
  The plan itself is never echoed (it can hold anything a client pasted).
- The check is in the route, not a pydantic model, because FastAPI's default 422 handler echoes the
  invalid input and a `NaN` in that echo would make the 422 itself a 500.

## Trade-offs and assumptions
- A separate module (not `advisor/verify.py`) keeps the check importable without FastAPI and avoids
  open PRs that edit `advisor/*`. PR #167 adds the same field check for the CLI's `--evaluate-plan`;
  the two could share `plan_problems` once both land.
- Booleans are rejected for the two numbers (`True` used to be read as 1). Generated plans never
  carry booleans there.
- Big JSON integers are accepted (no `float()` conversion, so no `OverflowError`).
- Plans produced by `/api/advisor/verification` are unchanged and evaluate as before.

## Not changed
- A non-object `plan` (for example `{"plan": NaN}`) is still rejected by pydantic and FastAPI's
  default handler, which echoes the input; that handler problem is app-wide and left for a follow-up.
- `evaluate_plan` itself and the CLI path are unchanged here.
