# Request validation errors: 422, not 500, when the input holds NaN or Infinity

## Problem
Python's `json`, which Starlette uses to read request bodies, accepts `NaN`, `Infinity` and
`-Infinity`. When pydantic rejects such a body, FastAPI's default `RequestValidationError` handler
echoes the rejected value in each error's `input` field, and `JSONResponse` renders with
`allow_nan=False`. Rendering the 422 raised `ValueError`, so the client got a 500 instead.

Reachable on every route with a pydantic body, for example:

| Request | On main |
|---|---|
| `POST /api/advisor/verification/evaluate` `{"plan": NaN}` | 500 (error `input` is `nan`) |
| same route, `{"other": Infinity}` (missing `plan`) | 500 (error `input` is the whole body) |
| `POST /api/sessions/{sid}/experiments` `{"snapshot_seq": NaN}` | 500 (`finite_number` error echoes `nan`) |

Python's own `json.dumps` writes `NaN` by default, so a Python client can send these without trying.

## Change
- New `backend/validation_errors.py` with `json_safe(value)`: returns the value with every
  non-finite float, at any depth, replaced by the token the client sent (`"NaN"`, `"Infinity"`,
  `"-Infinity"`). No FastAPI import, so it is unit-tested without the web stack.
- `backend/main.py` registers a `RequestValidationError` handler that returns exactly FastAPI's
  default body, `{"detail": jsonable_encoder(exc.errors())}`, passed through `json_safe`.

## Trade-offs and assumptions
- The echoed `input` keeps its place and shape; only non-finite floats become strings. Clients that
  read `detail[].loc`/`msg`/`type` see no change; a client comparing `input` to what it sent sees
  `"NaN"` instead of a number it could not have parsed as strict JSON anyway.
- Echoing the input was kept (not dropped) to stay identical to FastAPI's default for every
  ordinary 422; the handler only differs where the default would have crashed.
- The handler re-implements FastAPI's default body rather than calling
  `fastapi.exception_handlers.request_validation_exception_handler`, because that function renders
  the response itself and the sanitising has to happen before rendering.
- `json_safe` recurses; its depth is bounded by what `json.loads` and `jsonable_encoder` already
  walked for the same request.

## Not changed
- WebSocket validation errors (`WebSocketRequestValidationError`) close the socket and render no
  JSON body, so they are unaffected.
- Route-side checks that already answer 422 with `HTTPException` (and open PR #218 for the plan
  fields of the evaluate route) are untouched; this handler covers only pydantic's own rejections.
