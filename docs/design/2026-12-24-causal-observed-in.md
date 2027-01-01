# Context Influence Lab: "Observed in" for numeric message ids

Date: 2026-12-24 · Status: proposed

## Problem

The Context Influence Lab (`CausalExplorer` in `frontend/src/main.jsx`) lists each
message of the selected snapshot with an "Observed in" line, built by matching the
message against `GET /api/sessions/{sid}/provenance` items with `n.id===m.id`.

`backend/causal.py provenance()` turns every item id into a string (`str(msg['id'])`),
but snapshot messages keep the id their producer sent:

- `backend/context.py snapshot_context()` copies `msg.get('id', ...)` unchanged, so an
  SDK caller passing `{'id': 1, ...}` stores the number 1;
- `POST /api/external/sessions/{sid}/events` stores the JSON payload as sent, so an
  external harness posting `"id": 1` stores a number too.

For those messages the strict comparison `1 === '1'` is false and every row shows
"Observed in —", although the provenance graph lists the message.

## Decision

Move the match into a small pure module, `frontend/src/causalView.js`
(`observedIn(items, id)`, `sameMessageId(a, b)`), that compares ids as strings, the
same normalisation the backend already applies. `main.jsx` calls it; the unused
`item` lookup next to it (same strict comparison, never read) is dropped.
`null`/`undefined` ids never match, so a missing id cannot match an item whose id
is the string "undefined".

## Alternatives

- Stringify ids in `snapshot_context()`: does not cover external ingest or traces
  already stored, and changes what is stored.
- Return original id types from `provenance()`: other callers (and open PR #68) rely
  on string ids.

## Trade-offs

- String comparison treats `1` and `"1"` as the same message, as the backend already
  does; a trace that uses both for different messages would be merged here as well
  as in provenance.
- Frontend only; no API or storage change.

## Follow-up (not in this change)

- Ablation checkboxes send `m.id` as-is, so numeric ids reach
  `AblationRequest.remove_ids: list[str]` and Pydantic v2 answers 422. Sending
  `String(m.id)` is only correct once `experiment()` compares ids as strings (open
  PR #68); until then it would remove nothing silently.
- `provenance()`/`experiment()` raise `KeyError` (HTTP 500) for externally posted
  snapshot messages without `id`/`role`.
