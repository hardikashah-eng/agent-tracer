# TelemetryClient.tool(): a tracer outage never changes the tool's outcome

Date: 2026-12-24
Status: implemented
Touches: `backend/external_client.py`, `docs/INVESTIGATION.md`

## Problem

`TelemetryClient.tool(name, arguments, function)` wraps a live tool call with three
`emit()` calls. `emit()` raises on any transport failure (`URLError`, `HTTPError`, timeout),
and `tool()` did not catch it, so the tracer decided the tool's outcome:

| tracer state                         | before                                                       |
|--------------------------------------|--------------------------------------------------------------|
| down when `tool.before` is sent      | `URLError`; **the tool never ran**                           |
| fails on `tool.after` (503, timeout) | the tool ran (side effects done), caller gets `HTTPError`, result lost, caller may retry |
| fails on `tool.error`                | the tool's own exception is replaced by `HTTPError`          |

The caller cannot fix this from outside: catching the exception around `tool()` loses the
result. The rest of the repo already treats recording as best effort (`backend/instrument`
and `backend/hil/recorder.py` log and carry on).

## Decision

`tool()` sends its three events through `_emit_quietly()`, which calls `emit()` and, on any
exception, logs one warning per client and drops the event. The tool runs, its result is
returned and its own exception is re-raised unchanged.

Kept as before:

- `emit()` still raises, as `docs/GETTING_STARTED.md` documents ("handle telemetry exceptions
  in your application").
- `tool()` before `connect()` still raises `RuntimeError` without running the tool (a usage
  error, not an outage).
- With a healthy tracer the requests are byte-identical.

## Alternatives considered

- **Make `emit()` swallow errors.** Changes documented behaviour for every caller, including
  `connect()` users who rely on the exception.
- **Catch only `OSError`.** Misses `http.client.HTTPException`, a non-JSON answer
  (`ValueError`) and an unserialisable payload (`TypeError`, handled separately by open PR #172).
  Telemetry is not allowed to break the call whatever the cause, so the catch is broad.
- **Buffer and retry.** Out of scope; the client has no background thread today.

## Trade-offs and caveats

- Dropped events are lost: a trace can show `tool.before` with no `tool.after` (the UI shows
  the call as pending) or no events at all. Only the first failure per client is logged, so
  a long outage is one log line.
- An outage still costs up to the 5-second `urlopen` timeout per event (up to ~10 s per tool
  call when the tracer hangs rather than refuses).
- A wrong token (HTTP 401) is now a warning, not an exception, inside `tool()`; `connect()`
  still fails loudly on it.
