# Evidence Pack: order checks across a leap second

Date: 2026-12-22. Status: proposed.

## Problem

The schema's `timestamp` is RFC 3339 `date-time`, and the bundled validator accepts a leap second
(`23:59:60Z`), as RFC 3339 section 5.6 allows. `pack._when` parses timestamps with
`datetime.fromisoformat`, which rejects second 60, so `_when` returned None and `_order_errors`
skipped the pair. A session that started at `2016-12-31T23:59:60Z` and ended at
`2016-12-31T23:59:59.5Z` validated clean, though the end is before the start.

## Change

`_when` now returns an ordering key `(instant, leap, fraction)` instead of a bare `datetime`:

- an ordinary timestamp is `(instant, 0, 0)`;
- a leap second `hh:mm:60.f` parses as `hh:mm:59`, its instant is set to the last microsecond of
  that second, `leap` is 1 and `fraction` keeps its own microseconds.

So a leap second sorts after every instant of its `:59` second and before the next minute, and two
readings inside the same leap second still order by their fraction. Offsets are still compared in
UTC, because the first element is an aware `datetime`. `_when` is private and used only by
`_order_errors`.

## Trade-offs and assumptions

- No leap-second table: any `:60` that passes the format is treated as a leap second, whether or
  not one was inserted that day. The schema already accepts these; refusing them is a schema change.
- A leap second and `hh:mm:59.999999` share an instant in the key; the `leap` flag breaks the tie.
  Nothing outside the ordering check uses the key, so no caller sees the tuple.
- Precision stays at microseconds, as before (fractions past six digits are truncated).

## Tests

`tests/test_evidence_leap_second.py` (no FastAPI import): end before a leap-second start, a
leap-second end before the next-minute start, a leap second written with a `-08:00` offset, ordered
spans that must still pass, and the key's order around the leap second.
