# otlp_export: a malformed `--header` is a usage error, not a silent drop

Date: 2026-12-24 · Status: proposed

## Problem
`python -m backend.otlp_export --endpoint URL --header ...` built its headers with
`dict(h.split('=', 1) for h in args.header if '=' in h)`. An argument without `=` was
dropped without a word. The common case is the curl habit `--header "Authorization: Bearer ..."`:
the export went out with no Authorization header, and the user saw either a bare
`HTTP Error 401` from the collector (looks like a bad token, not a bad flag) or, on an open
receiver, a "successful" unauthenticated export. A curl-style value that happened to contain
`=` (base64 padding) was split into an invalid header name, and `http.client`'s error then
echoed that name — token included — to stderr.

## Decision
- New `parse_headers(values)` in `backend/otlp_export.py`: each argument must be `NAME=VALUE`
  with NAME matching the RFC 9110 token grammar. Anything else raises `ValueError`.
- `main()` turns that into `parser.error(...)` (exit 2, usage printed), before anything is sent.
- The message names the argument by position (`--header #2`) and never echoes its text, so a
  token is not printed to the terminal or CI logs.
- Values keep everything after the first `=` (`X-Team=a=b` → `a=b`); empty values stay allowed;
  a repeated name still keeps the last one (unchanged behaviour).

## Alternatives considered
- Also accept curl's `Name: value` form. Friendlier, but it widens the documented
  `NAME=VALUE` contract and makes `a: b=c` ambiguous. The error message shows the right form instead.
- Validate before loading the database. Nicer ordering, but that hunk sits next to the open
  #119 change in `main()`; validating where headers are built keeps the PRs conflict-free.

## Trade-offs
- Scripts that passed a junk `--header` and relied on it being ignored now exit 2. That was
  never documented behaviour and hid a real misconfiguration.
- `--header` without `--endpoint` is still accepted and ignored (out of scope; see follow-ups).

## Follow-ups
- Consider `parser.error` for `--header` given without `--endpoint`.
- Header values with CR/LF are still rejected later by `http.client` (exit 1, "export failed").
