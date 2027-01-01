# Store non-JSON payload values as text instead of raising into the agent

Date: 2026-12-24

## Problem

`SQLiteStore.save_many` serialises a session with a bare `json.dumps`. When an in-process agent
calls `tracer.emit(...)` (or `tracer.create(metadata=...)`) with a value JSON has no type for
(`datetime`, `date`, `set`, `Path`, `bytes`, `Decimal`, a tuple dict key ...), the save raises
`TypeError`. `emit` rolls the event back and re-raises, so the agent's own code fails because of
its telemetry: a tool that returned a `datetime` loses its result after its side effects happened.

Open PR #172 fixes the same class of value on the HTTP `TelemetryClient` side only; #173 handles
NaN/Infinity (a `ValueError`) in the same store.

## Decision

`SQLiteStore.save` (the path `create`, `emit` and restart re-persist use) first tries the existing
`save_many`. Only if that raises `TypeError` does it build a JSON-safe view with
`_jsonable_session` and save that. Clean sessions take exactly the old path; nothing is walked.

Conversion matches #172's choices so a value looks the same whichever way it arrives:

- `bytes`/`bytearray`: UTF-8, invalid bytes as U+FFFD
- `set`/`frozenset`: a list sorted by `repr` (stable across runs)
- anything else that is not `str`/`int`/`float`/`bool`/`None`/`dict`/`list`/`tuple`: `str()`
- a dict key JSON can't take (e.g. a tuple): `str(key)` (#172 leaves these raising)

Text made by conversion is redacted with the configured mode (`AGENT_TRACER_REDACT`), including
the field-name rule, because the tracer redacted the payload while the value was still an object:
`str()` of a config object can contain a key that redaction never saw.

Live view equals stored view (same reasoning as #173): events, metadata and breakpoints are the
tracer's own deep copies, so they are converted in place. The event dict that `emit` hands to
WebSocket subscribers is that same object, so `send_json` gets valid JSON, and a restart loads what
the UI showed. `state` is the agent's working dict, so it is converted on a copy and the agent's
objects are not touched (the stored `state` is text; the live one keeps its types).

## Placement

The change is in `save` plus two helpers placed after `load`, away from the hunks open PRs edit in
`backend/storage.py`: #173 (`_body`/`_finite` and the `json.dumps` line), #72 (the upsert line),
#39 (module top and bottom). `backend/tracer.py` is not touched; ten open PRs edit it.

## Trade-offs

- The value's type is lost (`"2026-12-24 09:30:00"`, not a datetime), as in #172.
- Two non-JSON keys that stringify alike collapse to one (last wins).
- Converted text uses the environment's redaction mode, not a `Tracer(redaction=...)` override,
  because the store does not know the tracer's mode. With an explicit `'off'` and the default env,
  converted text is still pattern-redacted (errs on the safe side).
- The event's `redacted` count does not include masks applied during conversion.

## Limits

- `save_many` called directly (log/OTLP import) is unchanged; those inputs come from JSON.
- A circular payload still raises `ValueError` and the event is rolled back.
- `redact_value` does not walk tuples or sets on the normal path; strings inside a tuple are stored
  unredacted today. Separate issue.
- NaN/Infinity stay #173's job.
