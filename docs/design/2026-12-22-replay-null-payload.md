# Replay export tolerates null event payloads

Date: 2026-12-22 · Status: implemented · Scope: `backend/replay.py` `records()`

## Problem
`records()` reads `e.get('payload', {}).get('call_id')` for **every** event. `dict.get`
returns the stored value when the key exists, so an event stored with `"payload": null`
(or a list/string) raises `AttributeError` before the event kind is even checked. One
unrelated event (for example an `agent.start` with a null payload) breaks fixture export,
safe CI export, replay and intervention for the whole session. A `tool.before` with a null
payload raised `TypeError` instead of the intended `ValueError('Replay requires captured
arguments')`. The API maps only `ValueError` to 422, so both surface as HTTP 500.

## Change
Normalise once per event: `payload = e['payload'] if it is a dict else {}`, and use it for
the call-id fallback and the `arguments` check. Captured responses are still copied as
stored (`response=e['payload']`), so a null tool response stays null in the fixture and
assertions report `missing_path`, as they already did.

## Why not elsewhere
`backend/diagnosis.py` has the same pattern at the snapshot/attribution lines, but open
PRs #78 and #79 rewrite those exact lines; changing them here would conflict. `redact.py`
`redact_events` passes `None` through `redact_value` harmlessly. Follow-up noted.

## Trade-offs
- Silently treating a non-object payload as empty hides malformed data; the alternative
  (reject with `ValueError`) would block export of an otherwise good session because of
  an event replay never uses. Tool events still fail closed through the existing checks.
- Producers in this repo (`tracer.emit`, importers, OTLP) already store `{}`; the null case
  comes from older or hand-edited stores and direct library callers, which the MCP reader
  and `diagnosis.py` line 19 already defend against with `or {}`.
