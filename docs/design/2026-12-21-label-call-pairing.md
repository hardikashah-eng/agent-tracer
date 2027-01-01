# Call labels cover one call, not every call that reused its id

Date: 2026-12-21. Status: implemented in `backend/labels.py`.

## Problem

A call-level label stores `call_id`, the call's family (`kind`, e.g. `tool`) and the seq of the
call's first event. `export_rows` ignored the family and seq and joined the label with every event
carrying that `call_id`. Call ids are not unique in a session:

- the tracer only keeps ids unique among *open* calls (`Tracer.emit` tracks `pending_calls`), so a
  caller-supplied id can come back once its first call ended;
- an llm call and the tool call it requested can share one id.

So a verdict on one call was exported against several, with `event_kinds` listing all of them and
`duration_ms` spanning from the first call's start to the last call's end.

## Change

`labels.call_events(events, family, call_id, seq=None)` returns the events of one call: events of
that family and id, split into occurrences the way `otlp_export._pair` pairs calls (a new start, or
a completion after one already arrived, opens the next occurrence). The occurrence holding the
label's stored seq is chosen. Events of other families (not `llm`/`tool`) that carry the id join the
occurrence whose seq range holds them. `export_rows` uses it for call targets.

`resolve_target` is unchanged: a label made with `call_id` still pins the first call with that id,
and the stored target shape is the same, so labels already in a database export correctly.

## Trade-offs and assumptions

- Labels whose `kind` is not `llm` or `tool` keep the old "every event with the id" behaviour.
- A stored seq that matches no occurrence exports with no events (`event_kinds: []`) rather than
  guessing another call.
- The API still cannot label a *later* call that reused an id by `call_id` alone (seq and call_id
  together are rejected); labelling one of its events by seq works. Allowing `call_id` plus `seq`
  is a follow-up.
