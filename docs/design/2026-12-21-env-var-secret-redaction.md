# Redact secrets under prefixed key names (`DB_PASSWORD=`, `GITHUB_TOKEN=`)

Date: 2026-12-21 · Status: proposed · Follows: [2026-12-12-secret-redaction.md](2026-12-12-secret-redaction.md)

## Problem

`docs/REDACTION.md` promises that the default `secrets` mode masks "secret-looking values after
`api_key=`, `password:`, `token=` and similar". The two `assigned_secret` patterns in
`backend/redact.py` start with `\b` right before the key word. Because `_` is a word character,
`\b` never fires inside an identifier, so the key word is only found when it stands alone or after
punctuation. Every prefixed name slipped through:

```
DB_PASSWORD=hunter2abc9                     -> stored as is
export GITHUB_TOKEN=abcd1234efgh5678        -> stored as is
AWS_SECRET_ACCESS_KEY=wJalrXUtnFEMI/K7...   -> stored as is
```

That is the most common way a coding agent leaks a credential: `cat .env`, `env`, `printenv` or a
CI log land in a `tool.after` result. Values with a known vendor shape (`sk-…`, `ghp_…`, `AKIA…`)
were still caught by shape; anything else (database passwords, AWS secret keys, internal tokens,
npm and CI tokens) reached SQLite, the API and the WebSocket in clear text.

## Goal

Mask the value after a secret-named key when the key has an identifier prefix, in both the quoted
and the unquoted form, without masking code, token counts or tokenizer configs that were readable
before.

## Design

- One shared key matcher, `_SECRET_KEY`, used by both `assigned_secret` patterns:
  `\b(?:[A-Za-z0-9]+_)*(?:<key words>)`. The optional `SEGMENT_` run lets the key word sit at the
  end of an identifier; the key word must still be followed directly by `[:=]` (after an optional
  quote), so `max_tokens=`, `total_token_count=` and `x_token_id=` do not match.
- Add `secret_access_key` to the key words, so `AWS_SECRET_ACCESS_KEY` (whose last word is just
  `KEY`) is recognised.
- The value rules are unchanged: the unquoted form still needs 8+ characters including a digit and
  no dots, brackets or parentheses, so `db_password = os.environ["DB_PASSWORD"]` and
  `my_token = get_token()` stay readable.
- The quoted form now skips a value wholly inside angle brackets. Prefixes make `"bos_token"`,
  `"eos_token"` and `"pad_token"` match the key matcher, and their values (`"<|begin_of_text|>"`)
  are tokenizer special tokens, common in ML traces, not credentials. This also stops the old
  pattern from masking `"token": "<|begin_of_text|>"`.
- Both forms skip a value that is only a shell variable reference (`"$SMOKE_TOKEN"`,
  `'${CI_TOKEN_2}'`, `DB_PASSWORD=$DB_PASS1`). With prefixes, commands such as
  `docker run --env AGENT_TRACER_INGEST_TOKEN="$SMOKE_TOKEN"` would otherwise have their variable
  name masked, which hides what the agent ran without protecting anything.

## Alternatives considered

- Add `_token` to `SECRET_FIELD_SUFFIXES` (dict keys). Field masking ignores the value's shape,
  so `bos_token`, `eos_token` and `next_page_token` values would all be masked. Not done here;
  dict keys such as `GITHUB_TOKEN` keep today's behaviour (see follow-ups).
- Match the key word anywhere (no boundary at all). Matches inside words such as `mytokenizer=`
  and is harder to reason about than whole identifier segments.
- Entropy scanning of every `NAME=value` line. High false-positive rate on hashes and IDs; the
  design note for redaction already rules it out.

## Testing

`tests/test_redact_prefixed_keys.py` (26 tests, no FastAPI needed): prefixed keys in shell,
`.env`, JSON and Python forms; a mixed `env` dump where only the two secrets are masked and
`HOME`, `PWD`, `MAX_TOKENS` and `PATH` stay; look-alikes left alone (token counts, `os.environ`
lookups, function calls, `OLDPWD`, tokenizer special tokens, shell variable references);
idempotency; end to end through `Tracer.emit()`; and `redact_value()` walking into lists.
14 of the 26 fail on `main`. The existing `tests/test_redact.py` still passes (36 of 37 when run with a stub for the FastAPI app;
the one API test needs FastAPI). Throughput on 100k-character adversarial strings stays linear
(about 0.04 s, against 0.02 s before).

## Risks

- New false positives: any `*_TOKEN`, `*_SECRET`, `*_PASSWORD` or `*_PWD` key with an 8+ character
  value (quoted) or a digit-bearing value (unquoted) is now masked, including opaque cursors such
  as `"next_page_token": "CiAKGjBp…"` or a Kubernetes secret's name. `off` mode and the
  `redacted` count remain the escape hatch.
- A real secret wholly inside `<…>`, or one shaped exactly like `$NAME` (a `$` followed only by
  letters, digits and `_`), is no longer masked. Rare, and the vendor-shape patterns still apply.
  `"$ecret123!"` is still masked because `!` cannot appear in a variable name.

## Trade-offs and assumptions

- Chose readability-preserving value rules over broader masking: prefixed keys reuse exactly the
  value rules un-prefixed keys already had, so behaviour is predictable.
- Assumed identifier segments are ASCII letters and digits joined by `_`; kebab-case keys already
  worked through `\b`.
- Kept the change in `backend/redact.py` only; no open pull request edits that file.

## Follow-ups

- Decide whether dict keys such as `GITHUB_TOKEN` or `NPM_TOKEN` should be field-masked (needs an
  allow-list for tokenizer keys like `bos_token`).
- `backend/advisor/judge.py` keeps its own smaller redactor for LLM-judge excerpts; route it
  through `backend/redact.py` so both paths share one pattern table.
- User-supplied patterns from a file, already listed in the original design.
