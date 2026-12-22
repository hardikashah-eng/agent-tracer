# Mask secret fields inside dotted attribute names (`http.request.header.cookie`)

Date: 2026-12-22 · Status: proposed · Follows: [2026-12-12-secret-redaction.md](2026-12-12-secret-redaction.md)

## Problem

`docs/REDACTION.md` promises that the default `secrets` mode masks "any string under a field such
as `authorization`, `api_key`, `password`, `client_secret`, `cookie`". `is_secret_field()` in
`backend/redact.py` compared the *whole* key with that list, so only bare names matched:

```
is_secret_field('cookie')                              -> True
is_secret_field('http.request.header.cookie')          -> False
is_secret_field('http.request.header.authorization')   -> False
is_secret_field('rpc.grpc.request.metadata.authorization') -> False
is_secret_field('set_cookie')                          -> False
```

The OpenTelemetry HTTP semantic conventions (stable) record headers as
`http.request.header.<key>` and `http.response.header.<key>`, with `<key>` the lower-cased header
name, and gRPC metadata as `rpc.grpc.request.metadata.<key>`. Harnesses that forward span
attributes as event payloads or session metadata (through `Tracer.emit()`, `Tracer.create()` or
the ingest API) therefore kept cookies and non-`Bearer` auth headers (`Token …`, custom API keys)
in clear text in SQLite, the API and the WebSocket. Values with a known shape (`Bearer …`,
`sk-…`) were still caught by pattern; a session cookie never is.

Scope note: the OTLP importers in this repo (`backend/otlp.py`, and the receiver in open PR #42)
are metadata-only and do not copy attributes into payloads, so OTLP *file imports* were not
affected. The gap is in payloads and metadata that callers send themselves.

## Design

- `is_secret_field()` checks the whole lower-cased key, then its last dotted segment, against the
  same secret-name rules. Nothing new is added to the name list.
- Names are compared with `_` read as `-` (`set_cookie` = `set-cookie`, `x_api_key` = `x-api-key`),
  and the `*_secret` / `*_password` / `*_api_key` suffix rule also accepts the `-` spelling.
- Value rules are unchanged: only non-empty strings are masked by name; numbers, booleans and
  `null` are kept.

## Alternatives considered

- Check every dotted segment: `cookie.max_age` or `password.length` would mask the wrong thing.
  The last segment is where OTel puts the header or metadata key.
- Add the full OTel names to `SECRET_FIELDS`: one entry per header and per prefix
  (request/response, HTTP/gRPC), easy to miss one.
- Mask every `http.request.header.*` attribute: hides `content-type`, `user-agent` and the like,
  which are useful for debugging and not credentials.

## Testing

`tests/test_redact_dotted_field_names.py` (7 tests, no FastAPI import): OTel header and gRPC
metadata names, underscore spellings, ordinary dotted names left alone, a flattened attribute dict,
numbers and `off` mode kept, imported events, and the SQLite file bytes through `Tracer`.
6 of the 7 fail on `main`; the existing `tests/test_redact.py` name tests still pass.

## Trade-offs and assumptions

- Wider matching means a few more false positives: any key whose last dotted segment is a secret
  name (`ui.cookie` holding a non-secret string) is now masked. That is the safer direction for a
  redactor, and `off` mode plus the `redacted` count remain the escape hatch.
- Treating `_` and `-` as the same also widens the suffix rule to `*-secret`, `*-password`.
- Assumed dots separate attribute segments, as in OTel and OpenInference; keys with literal dots
  in a header name are not a concern because HTTP header names cannot contain `.` in practice.

## Limits and follow-ups

- OTel records header values as `string[]`. On `main`, a list under a secret-named field is not
  masked by name; open PR #86 adds that, and it calls `is_secret_field()`, so once both land the
  OTel list form (`{"http.request.header.cookie": ["…"]}`) is masked too. This change stays out of
  #86's hunks.
- WSGI/CGI spellings (`HTTP_COOKIE`, `HTTP_AUTHORIZATION`) are still not matched.
- `docs/REDACTION.md` should mention dotted names; it is left alone here because open PRs #50 and
  #86 both edit the lines where it would go.
