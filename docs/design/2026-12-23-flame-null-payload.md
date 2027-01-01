# Flame view tolerates null event payloads; label values accept `.5`

Date: 2026-12-23 · Status: implemented · Scope: `frontend/src/spanInsights.js` `usageDetails()`,
`frontend/src/labels.js` `parseLabelValue()`

## Problem 1: one null payload breaks the flame view
`buildSpans()` (flame.js) calls `usageDetails(e.payload)` for every paired completion.
`usageDetails(payload={})` relies on a default parameter, which only replaces `undefined`;
a stored `"payload": null` reaches `payload.tokens` and throws `TypeError`, so a single such
event (for example a `tool.after` from an older or hand-edited store, or a direct library
caller) stops the whole session's flame graph from building. The backend counterpart was
fixed for replay export in PR #122; producers in this repo (`tracer.emit`) already store `{}`.

### Change
Normalise inside `usageDetails`: anything that is not an object becomes `{}`. Fixing the
shared helper (rather than the call site) also covers `spanInsights()` and any future caller.
Usage for such an event is reported as unavailable (`null`), never zero, matching the
existing "absent metrics stay unavailable" rule.

## Problem 2: `.5` is stored as a category
`parseLabelValue` matched numbers with `^-?\d+(\.\d+)?$`, so `.5` and `-.25` fell through
and were saved as the string categories `".5"` / `"-.25"`, splitting a numeric label's
values across two types. The pattern now also accepts a leading-dot fraction. `.`, `-`,
`5.`, `1e3`, `+1` and `v1.2` are unchanged (still categories) to keep the change minimal.

## Trade-offs
- Treating a non-object payload as empty hides malformed data instead of flagging it; the
  alternative (throw or a marker) would still lose the span's timing for a metrics-only field.
- Labels already stored as `".5"` are not migrated; only new entries parse as numbers.
- `5.` and exponent forms stay categories; widening further risks turning version-like or
  free-text values into numbers.
