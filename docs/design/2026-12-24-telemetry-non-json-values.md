# TelemetryClient: send non-JSON values as text

Date: 2026-12-24
Status: implemented
Touches: `backend/external_client.py`

## Problem

`TelemetryClient._post` serialised payloads with a bare `json.dumps`. Any value JSON has no
type for (`datetime`, `pathlib.Path`, `bytes`, `set`, `Decimal`, an enum, a dataclass, ...)
raised `TypeError` inside the telemetry client, which broke the agent's own work:

- `client.tool('clock', {}, now)` where `now()` returns a `datetime`: the tool runs, then
  recording `tool.after` raises, so the caller loses the result of a call that already had
  its side effects (and may retry it).
- `client.tool('read', {'path': Path('x')}, read)`: recording `tool.before` raises, so the
  tool never runs.
- `instrument(client, telemetry=...)`: the recorder swallows the error, so the `llm.after`
  is silently dropped and the call stays pending in the UI.

## Decision

Pass `default=_jsonable` to `json.dumps`:

| value                | sent as                                   |
|----------------------|-------------------------------------------|
| `bytes`, `bytearray` | UTF-8 text, invalid bytes as U+FFFD       |
| `set`, `frozenset`   | list sorted by `repr` (stable across runs)|
| anything else        | `str(value)`                              |

Values JSON already handles are serialised exactly as before (byte-identical body).

## Alternatives considered

- **Catch the error in `tool()` and skip the event.** Keeps the agent running but loses the
  event, and `tool()`'s hunk is being changed by the open record/replay PR.
- **`repr()` instead of `str()`.** More precise for strings inside containers, but noisier for
  the common cases (`datetime`, `Path`, `Decimal`) that `str()` renders as users expect.
- **Recursive normaliser.** Would also fix non-string dict keys (e.g. tuples), but has to
  re-implement `json`'s cycle detection; not worth it for a rare case.

## Trade-offs and caveats

- A non-JSON value now reaches the server as its `str()` text. The server's redaction still
  scans that text (`assigned_secret` and the key patterns match `Config(api_key='...')`), but
  field-name redaction no longer applies inside the object, since it is now one string.
- The type is not preserved: the trace shows `"2026-12-24 09:30:00"`, not a datetime.
- Not fixed here: tuple dict keys still raise `TypeError`; `float('nan')` is sent as `NaN`,
  which the server's SQLite store serialises with `allow_nan=False`, so persisting that event
  should fail (read from the code, not run end to end: FastAPI is not installed here).
