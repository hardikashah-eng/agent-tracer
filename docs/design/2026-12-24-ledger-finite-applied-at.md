# Savings ledger: reject a non-finite `applied_at`

Date: 2026-12-24 · Status: implemented on `claude/2026-12-24-ledger-finite-applied-at`

## Problem
- `POST /api/advisor/ledger` takes `applied_at: float | None`. FastAPI parses JSON bodies with
  `json.loads`, which accepts `NaN`, `Infinity`, `-Infinity` and out-of-range numbers such as
  `1e999` (read as `inf`). Pydantic's `float` allows all of them by default.
- `make_entry` stored the value, and `SQLiteLedger.add` wrote it with `json.dumps`, which also
  allows them. The row was saved before the response was built.
- Responses are rendered with `allow_nan=False`, so the POST itself returned 500, and so did
  every later response that carries the ledger: `GET /api/advisor/ledger`, `GET /api/advisor` and
  `GET /api/sessions/{id}/advisor`. The Harness Advisor panel could no longer analyze anything,
  and since the entry never reached the client, the UI could not delete it. Recovery meant
  editing the SQLite file. A Python client sends `NaN` for `float('nan')` without complaint.

## Change
- `advisor_ledger_add` calls a new `finite_applied_at()` first, which answers 422
  "applied_at must be a finite number of Unix seconds" for `NaN`, `Infinity`, `-Infinity` and
  `1e999` before anything is stored. Omitted, `null` and finite numbers behave as before.
- The check is in the route, not in `LedgerRequest`. A first version used
  `Field(allow_inf_nan=False)`, but pydantic's error echoes the input, and FastAPI's default 422
  body is rendered with `allow_nan=False`, so CI showed the refusal itself turning into a 500.
- `docs/HARNESS_ADVISOR.md` says the field is Unix seconds and must be finite.

## Alternatives considered
- Check in `advisor/ledger.make_entry`. Not done here: the API boundary is where a stored,
  server-breaking value enters.
- A model constraint, or a custom validation-error handler. The constraint's 422 can't be
  rendered (see above), and a global handler would change every route's error body. The CLI's `--applied-at` (`type=float`) also accepts `nan` and `inf` and
  writes them to the JSON ledger file; that is a follow-up in `backend/advisor/`.
- Serialize responses with `allow_nan=True`. Rejected: the output would not be valid JSON and
  the browser's `JSON.parse` would fail instead.

## Trade-offs and assumptions
- A ledger row that already holds a non-finite `applied_at` (written before this fix) still
  breaks the ledger responses. It has to be deleted by id (`DELETE /api/advisor/ledger/{id}`,
  id read from the `advisor_ledger` table). Skipping such rows on read was left out to keep
  this change at the boundary.
- Finite but absurd values (negative, far future) are still accepted; they serialize and only
  affect that entry's before/after windows.

## Tests
- `tests/test_ledger_finite_applied_at.py`: builds `finite_applied_at` from `backend/main.py`'s
  source with `ast` so it runs without FastAPI (non-finite refused with a renderable 422,
  finite and missing kept, route checks before storing),
  plus an API test, skipped when FastAPI is missing, that posts raw `NaN`/`Infinity`/`1e999`
  bodies, expects 422, checks nothing was stored and that the ledger and advisor still answer 200.
