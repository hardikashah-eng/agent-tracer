# Use the store's secret redactor for LLM-judge excerpts

## Problem

The Harness Advisor's optional LLM judge (`backend/advisor/judge.py`) sends trace excerpts
(goal, tool arguments, tool results, model output) to a configured endpoint, which may be a
hosted API. Its module docstring promises that excerpts pass a secret redactor first, but the
judge used its own four regexes, which miss common credential shapes:

- prefixed names: `AWS_SECRET_ACCESS_KEY=…` (`secret` is followed by `_ACCESS_KEY`, not `=`);
- `Authorization: Basic …`, AWS access key IDs (`AKIA…`), GitHub app tokens (`ghs_…`),
  JWTs and PEM private keys;
- secret-named fields in structured values, such as `{"cookie": "sessionid=…"}`.

The advisor reads sessions from JSON or OTLP files as well as from the store, and the store
can run with `AGENT_TRACER_REDACT=off`, so the judge cannot rely on stored data being redacted.

## Change

- `redact()` runs `backend.redact.redact_text(text, 'secrets')` first, then the judge's own
  patterns (kept for bearer tokens, short `key: value` pairs and e-mail masking).
- The judge's key/value pattern now accepts a name prefix (`AWS_SECRET_ACCESS_KEY`,
  `DB_PASSWORD`, `OPENAI_API_KEY`) and skips values that are already `[REDACTED…]`. A
  lookbehind anchors the prefix at a name boundary and the prefix is capped at 64 characters,
  so long base64 results stay linear (1.5 MB of base64 in about 0.3 s for these patterns).
- `excerpt()` runs `redact_value(value, 'secrets')` on non-string values before serialising
  them, so secret-named fields (`cookie`, `x-api-key`, `aws_secret_access_key`, …) are masked
  by name. Redaction still happens before truncation, so a secret cut at the limit leaves no head.

## Decisions

- The judge always redacts in `secrets` mode, whatever `AGENT_TRACER_REDACT` says: that
  variable governs what is stored locally, and the judge is a send to another service.
- Names such as `max_tokens` or `input_tokens` are not treated as secrets (the name must end
  in the secret word right before `:` or `=`), so token counts stay readable for the judge.
- Improvements to `backend/redact.py` in other open PRs (dotted names, lists, tuples) flow
  into the judge automatically; this change does not edit that module.

## Limits

- Pattern-based redaction cannot catch every secret (for example a bare random string with no
  name or known prefix). Prefer an on-prem judge endpoint for sensitive traces.
- `[REDACTED]` markers change the text the judge sees; verdict caching keys on the prompt, so
  a cached verdict is not reused for a prompt whose redacted text changed.
