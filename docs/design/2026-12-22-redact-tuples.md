# Redact secrets inside tuples

Date: 2026-12-22 · Status: proposed

## Problem

`backend/redact.py` `redact_value` walked strings, dicts and lists, and returned any
other value unchanged. An in-process agent passes plain Python payloads to
`tracer.emit` / `tracer.checkpoint` (README "Integrate with your own harness"), and tool
arguments there are often tuples: `*args`, an argv, header pairs. A tuple skipped
every check, pattern and field alike, so

    tracer.emit(s, 'tool.before', 'http', {'args': ('GET', f'Authorization: token {key}')})

kept the key in the live event, sent it to WebSocket subscribers, and stored it in
SQLite, where `json.dumps` writes the tuple as a JSON array. The same payload with
a list was masked. The module docstring promises that the original value never
reaches SQLite or the UI.

## Change

`redact_value` treats a tuple as it treats a list and returns a list. That is the
type the store writes and a restored session reads back, so a live session and the
same session after a restart now hold the same payload.

## Trade-offs and assumptions

- A tuple in a live event payload becomes a list. Analysis code already reads
  restored sessions, where it is a list, so nothing that worked on restored
  sessions changes. Code that checked `isinstance(x, tuple)` on a live payload
  would see a list; nothing in the repo does.
- A tuple directly under a secret-named key (`{'password': ('a', 'b')}`) is
  pattern-redacted item by item, not field-masked. Field masking of containers is
  the subject of open PR #86, which checks `(str, dict, list)`; adding `tuple`
  there is a one-word follow-up once both land.
- Sets, SDK objects and other non-JSON values are still returned unchanged; the
  store's `json.dumps` rejects them, so `emit` fails instead of storing them.

## Tests

`tests/test_redact_tuples.py` (no FastAPI imports): a tuple, tuples nested in
tool arguments, `redact_events`, and a `Tracer` with a SQLite store all mask a
secret held in a tuple (these fail on main); off mode, idempotence, and live vs
restored payloads match.
