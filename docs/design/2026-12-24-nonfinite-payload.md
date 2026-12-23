# Store NaN and Infinity in event payloads as null

Date: 2026-12-24 · Scope: `backend/storage.py` (`SQLiteStore.save_many`) · Status: proposed

## Problem

`SQLiteStore.save_many` writes each session with `json.dumps(..., allow_nan=False)`, so a
single `float('nan')`, `inf` or `-inf` anywhere in a session makes the save raise
`ValueError`. Python's `json` module produces and accepts those values by default, so they
reach the store from every ingest path:

| Path | What happens on main |
| --- | --- |
| In-process `Tracer.emit` (`checkpoint`, instrumented SDKs) | `emit` rolls the event back and re-raises `ValueError` into the agent's own code: telemetry crashes the agent. |
| `TelemetryClient.emit` → `POST /api/external/sessions/{sid}/events` | The client sends `NaN` (Python's default), Starlette parses it, `emit` raises, the route returns 500, and `TelemetryClient.tool` raises `HTTPError` after the tool already ran. The event is lost and the agent crashes unless it catches telemetry errors. |
| Log import (`python -m backend.importers`, `import_recorded`) | A `NaN` in one tool argument (`json.loads` accepts it) fails `save_many` for the whole batch: every session in the run is dropped and the CLI exits with a traceback. |
| `POST /api/external/otlp` (`import_timelines`) | `parse_otlp` only copies counts and short text, so non-finite values do not reach the payload today; the same batch-wide failure applies if that changes. |

## Change

`save_many` serialises each session through `SQLiteStore._body`. The fast path is the
existing strict `json.dumps`. Only when it raises `ValueError` does `_finite` walk the
session's fields and replace each non-finite float with `None` (a non-finite float dict key
becomes the text `json` would have written, `"NaN"` / `"Infinity"`), then serialise again
strictly. The walk edits dicts and lists in place (tuples become lists), so the live session,
the event object that `emit` returns and hands to WebSocket subscribers, and the stored row
all hold the same value. Without that, the API's strict `JSONResponse` would 500 on the
session until a restart, and the browser's `JSON.parse` would reject the WebSocket frame.

## Why null instead of rejecting

- Telemetry should not decide whether the agent's work succeeds, and one unrepresentable
  number should not cost the other fields of the event, the rest of the session or a whole
  import batch.
- `null` is what `JSON.stringify` writes for `NaN` and `Infinity`, and numeric readers in the
  backend and frontend already treat a missing number as unknown. A string such as `"NaN"`
  would turn a numeric field into text that arithmetic (usage sums, cost, perf gates) would
  have to special-case.

## Trade-offs and assumptions

- `NaN`, `Infinity` and `-Infinity` all become `null`, so the stored trace no longer says
  which one it was. An event-level marker could record that; left out to keep the stored
  shape unchanged.
- The store edits the session in place on this rare path. That is intentional (memory and
  disk agree) and only touches values that could not be stored anyway; sessions without
  non-finite values are not walked or rebuilt.
- A circular payload still raises `ValueError` as before; the walk stops at a repeated
  container instead of recursing forever.
- The fix is in `SQLiteStore` only. A future Postgres store (open PR #39) would need the
  same handling.
- Other non-JSON values passed to the in-process `emit` (datetime, set, tuple dict keys)
  still raise `TypeError`; that is a separate change.
