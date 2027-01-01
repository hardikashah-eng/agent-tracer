# Diagnosis: attribute tool results by explicit link before tool name

Date: 2026-12-21
Status: Implemented (`backend/diagnosis.py`)

## Problem

`diagnose()` raises "Tool result lacks prompt attribution" for a `tool.after` event
when no later `context.snapshot` message credits it. It matched on the tool **name**
only (`message.source == event.name`). That gave two wrong answers:

- When one tool runs twice and the prompt carries only the first result, the
  message's `source` still equals the tool name, so the unused second result is
  hidden (missed finding), even when the message says which event it came from
  (`source_event_seq`, kept by `snapshot_context`).
- When a message names its event by `source_event_seq` but its `source` label is
  something else (for example the snapshot's `provenance` default), a result that
  was used is reported as unattributed (false finding).

## Decision

A new helper `_attributes_result(message, event)` decides per message:

1. `source_event_seq` present: attributed only if it equals the event's `seq`.
2. Else `tool_call_id` present and the event has a `call_id`: attributed only if equal.
3. Else fall back to the old name match.

The helper sits at the end of the module so it stays clear of PR #78's hunks
(imports, helpers at the top, and the instruction-removal loop).

## Trade-offs

- An explicit link that is wrong (stale seq after re-import) now produces a
  finding where name matching would have stayed silent. We prefer the explicit
  instrumentation because the finding is low priority and tentative.
- `seq` values are compared as strings so a JSON client sending `"4"` still matches 4.
- `snapshot_context` does not keep a per-message `tool_call_id`; that branch only
  applies to snapshots emitted directly with that field.

## Not changed

`backend/efficiency.py` has the same name-only pattern for `unused_tool_result`;
it is left alone because open PR #77 edits that file. Follow-up once #77 lands.
