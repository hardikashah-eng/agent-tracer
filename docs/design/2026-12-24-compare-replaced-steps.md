# Compare: report replaced steps as "replaced", not "changed"

Date: 2026-12-24 · Status: implemented

## Problem
`backend/comparison.py` aligns steps with `difflib.SequenceMatcher` and walks every opcode with
`zip_longest`. Inside a `replace` block the two sides are *different* steps (say baseline
`tool.call fetch` vs candidate `tool.call delete_file`), but the difference came out as
`type: "changed"` with `step` set to the baseline step only. That is exactly what a modified
`fetch` (same step, new arguments) looks like, so the compare view, `/api/compare` and the
trace MCP `compare_sessions` summary all said "fetch changed" when the agent actually called a
different tool. The candidate's step name survived only inside the raw `candidate` event.

## Decision
- New difference type `replaced` when both sides exist and their alignment keys differ.
  `changed` keeps meaning "same step, different payload".
- New field `candidate_step` on every difference (`null` for `missing`). `step` is unchanged
  (baseline key, or candidate key for `added`) so existing readers keep working.
- The trace MCP summary appends `-> candidate step [...]` for a replaced first divergence.

## Alternatives
- Emit a `missing` + `added` pair per replaced step: classic diff semantics, but the first
  divergence would then claim the candidate step is "absent" at a seq where it has one.
- Change `step` to carry both keys: breaks the `step.join(' · ')` rendering in the UI and any
  external reader that expects a 3-element list.

## Trade-offs and limits
- `type` gains a new value; a consumer that switches on exactly `changed|missing|added` sees an
  unknown value for replaced steps (previously mislabelled as `changed`).
- The Investigation panel's one-line "First observed difference" still shows only `step`; it is
  in a line an open PR edits, so the UI label is a follow-up. The full JSON report in the panel
  shows `type` and `candidate_step`.
