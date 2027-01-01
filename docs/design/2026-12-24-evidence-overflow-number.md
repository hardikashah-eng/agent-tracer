# Evidence packs: refuse numbers that overflow to Infinity

Date: 2026-12-24 · Status: proposed · Area: `backend/evidence/pack.py` (`parse_pack`)

## Problem

`parse_pack` promises a strict parse with no `NaN` or `Infinity`. It refuses the literals through
`json.loads(parse_constant=...)`, but Python's `json` reads a number too large for a double, such
as `1e999`, `-1e999` or `2.5e+308`, as `inf` without calling `parse_constant`.

Such a value in an `x-` extension field (the schema allows any value there) passed every check:
`python -m backend.evidence validate pack.json` printed `valid` and exited 0. The same pack then
failed `python -m backend.evidence digest` with `Out of range float values are not JSON compliant: inf`,
and `with_digest` raised a bare `ValueError`, because the `agent-tracer-c14n-v0` canonical form
does not allow non-finite numbers. In a typed field (for example a count) the error said
`got Infinity`, a value the file never contained. `1e999` and `1e400` are different texts that
read as the same value, which is the ambiguity the strict parse exists to prevent.

## Change

`parse_pack` passes `parse_float=_finite_float`, which raises `PackError`
(`1e999 is out of range for a JSON number (it would read as Infinity)`) for a non-finite result.
The CLI already reports a `PackError` as `unreadable` with exit code 2, the same as `NaN`.
`docs/evidence-pack.md` names the new case.

## Trade-offs and assumptions

- Underflow is left alone: `1e-999` reads as `0.0`, a finite value that canonicalizes. Refusing it
  would reject packs that other JSON tools read without complaint.
- `parse_float` runs one Python call per number with a fraction or exponent. Packs hold few such
  numbers, so the cost is negligible.
- Very long integers (no fraction or exponent) still parse as Python `int` and canonicalize; they
  are out of scope here.
- Packs built in memory and passed to `with_digest` with `float('inf')` still raise `ValueError`;
  `validate_pack` already reports them via `_integrity_errors` when sealed.
- Stricter parsing: a file with such a number that `validate` called valid is now `unreadable`.
  It could never be sealed, so no sealed pack changes status.
