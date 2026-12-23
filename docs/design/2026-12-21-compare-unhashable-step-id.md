# Compare: hashable keys for structured `step_id` values

Date: 2026-12-21

## Problem

`backend/comparison.py` aligns two sessions by building a dict key
`(kind, payload.step_id or name, occurrence)`. Event payloads accept any JSON, so a
`step_id` can be an object or a list (for example `{"phase": "plan", "n": 1}`). Those
values are not hashable, so `compare()` raised `TypeError: unhashable type: 'dict'`. Both the
HTTP compare endpoint (`main.py`) and the `compare_sessions` tool in `trace_mcp.py` call it, so
comparing any session that carries such a step failed outright.

## Decision

Add `step_key(value)` and pass the identity through it:

- A hashable value (str, int, None, ...) comes back unchanged, so string and integer ids give
  exactly the same keys and the same `step` lists in the report as before.
- An unhashable value becomes canonical JSON (`json.dumps(..., sort_keys=True, default=str)`),
  so equal objects align even when their keys are in another order.

The `or e['name']` fallback is kept as-is, so falsy ids (`0`, `""`, `{}`) still fall back to
the event name as they did before.

## Scope

Only `comparison.py` keys on `step_id`. `efficiency.py`, `replay.py` and `trials.py` do not
read it. `otlp_export.py` passes it to `_attr`, which already drops non-scalar values, and
`otlp.py` only ever stores a string.

## Trade-offs

- In the report, a structured `step_id` appears as its JSON string in `step`, not as the
  original object. The full events (`baseline` / `candidate`) still carry the original value.
- A string `step_id` whose text equals the JSON of an object `step_id` would align with it.
  This needs two runs to disagree on the type of the same step and is not worth a type tag
  that would change existing keys.
