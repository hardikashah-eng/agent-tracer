# Mask lists and objects under secret-named fields

Date: 2026-12-22 · Status: proposed · Follows: [2026-12-12-secret-redaction.md](2026-12-12-secret-redaction.md)

## Problem

`redact_value()` masks a field by name (`cookie`, `set-cookie`, `authorization`, `password`,
`client_secret`, `*_api_key`, ...) only when its value is a string. Any other value fell through to
the generic walk, which masks strings only when they match a credential *pattern*. So:

```
{"set-cookie": ["sessionid=...", "csrftoken=..."]}      -> stored as is
{"authorization": ["Token abc"]}                          -> stored as is
{"password": {"current": "...", "previous": "..."}}       -> stored as is
```

Lists are common: Node's `res.headers['set-cookie']` is always an array, and multi-valued headers
are often serialised as lists. Session cookies reached SQLite, the API and the WebSocket in clear.

## Design

- New `_mask_secret_field(value, mode)`: under a secret-named key, a string is masked as
  `[REDACTED:field]`; a list or dict is rebuilt with every string inside masked the same way,
  recursively (same depth cap of 64 as `redact_value`).
- Numbers, booleans, `null` and empty strings are kept, as `docs/REDACTION.md` already promises
  ("Numbers and booleans are never masked") and `tests/test_redact.py` asserts.
- A string that already starts with `[REDACTED:` is not re-masked, so redaction stays idempotent;
  it is still pattern-matched, as before.
- The count returned is one per masked string, so `event['redacted']` stays a count of values removed.

## Alternatives considered

- Mask the whole container as one `[REDACTED:field]` string: changes the value's JSON type, which
  can break UI code that expects a list, and hides how many values there were.
- Also mask numbers under secret names (`{"password": 12345678}`): a real gap for numeric PINs, but
  it contradicts the documented contract and an existing test (`access_token: 12345` kept). Left as
  a follow-up decision for the owner.

## Testing

`tests/test_redact_secret_field_containers.py` (9 tests, no FastAPI import): lists, objects and
nested containers under secret fields, short values no pattern would catch, numbers/booleans/empty
kept, non-mutation and idempotency, off mode, imported events, and the SQLite file bytes through
`Tracer`. 7 of them fail on `main`.

## Risks and follow-ups

- A non-secret value stored in a list under a secret-named key is now masked (for example a
  `password` object holding a free-text hint). That is the safer direction for a redactor.
- Numeric secrets under secret names stay readable (see above).
