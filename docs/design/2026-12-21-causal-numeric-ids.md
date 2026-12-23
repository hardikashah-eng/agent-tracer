# Context ablation: compare message ids as strings

## Problem

`backend/causal.py` `experiment()` checked requested ids against
`str(m['id'])`, but filtered messages and ran the system/developer guard
against the raw `m['id']`. `snapshot_context()` keeps whatever id the caller
gave a message, so ids can be integers, while the HTTP API sends
`remove_ids` as strings. With numeric ids:

- the unknown-id check passed, but no message was removed, so the ablation
  reported zero change;
- the guard never matched, so a system or developer message could be named
  for removal without the error (it was not actually removed either, because
  of the first point, but the guard was bypassed).

## Change

Normalise once at the top of `experiment()`: `remove_ids` becomes a list of
strings and a set `remove`; every comparison uses `str(m['id'])`.
`removed_ids` in the result is that string list.

## Trade-offs and assumptions

- Ids are compared by their string form, so `1` and `'1'` are the same
  message. A snapshot that holds both an int `1` and a string `'1'` would
  remove both; that is unlikely and already ambiguous in the UI.
- `removed_ids` in the result now always holds strings, even if a Python
  caller passed integers.
- `main.py` is untouched; its request model already sends strings.
