"""Makes FastAPI's 422 body renderable when the rejected request input holds NaN or Infinity.

Python's `json` (which Starlette uses to read request bodies) accepts `NaN`, `Infinity` and
`-Infinity`. When pydantic rejects such a body, FastAPI's default handler echoes the offending
input in each error's `input` field, and `JSONResponse` renders with `allow_nan=False`, so the
422 itself raised `ValueError` and the client got a 500. `json_safe` swaps each non-finite float
for the token the client sent, so the 422 keeps its usual shape and stays strict JSON.

Kept free of FastAPI imports so it can be tested without the web stack installed.
"""
from __future__ import annotations

import math


def _token(value: float) -> str:
    if math.isnan(value):
        return 'NaN'
    return 'Infinity' if value > 0 else '-Infinity'


def json_safe(value):
    """`value` with every non-finite float (in nested dicts, lists and tuples) replaced by its JSON token.

    Finite numbers, strings, booleans and None are returned unchanged; tuples become lists,
    as they would in JSON.
    """
    if isinstance(value, float):
        return value if math.isfinite(value) else _token(value)
    if isinstance(value, dict):
        return {key: json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [json_safe(item) for item in value]
    return value
