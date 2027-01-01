# Secret redaction

Every event payload and session metadata value is redacted **before** it is stored in SQLite,
returned by the API or sent over the WebSocket. This covers the in-process tracer, the external
ingest API, OTLP imports and coding-agent log imports (`python -m backend.importers`, tool error
details included). The original value is never kept.

| `AGENT_TRACER_REDACT` | What is masked |
| --- | --- |
| `secrets` (default) | API keys and tokens by shape (Anthropic, OpenAI, AWS access key IDs, GitHub, GitLab, Slack, Google, Stripe, Hugging Face), JWTs, PEM private keys, `Bearer`/`Basic` credentials, passwords in URLs, secret-looking values after `api_key=`, `password:`, `token=` and similar (also with an identifier prefix, as in `DB_PASSWORD=`, `GITHUB_TOKEN=` or `AWS_SECRET_ACCESS_KEY=`), and any string under a field such as `authorization`, `api_key`, `password`, `client_secret`, `cookie` or `*_api_key` |
| `strict` | all of the above, plus e-mail addresses, IPv4 addresses and card numbers (Luhn-checked) |
| `off` | nothing; payloads are stored as sent |

A masked value reads `[REDACTED:<kind>]`, for example `[REDACTED:openai_key]`, and the event gets
`"redacted": <count>` so you can see that something was removed. Redaction runs again safely on
already-redacted text.

Limits: this is pattern matching, not a guarantee. Secrets in unusual formats, short
passwords in free text, or personal data in `secrets` mode are not caught. Keep the server on
localhost, and redact domain-specific data in your harness before sending it.
Numbers and booleans are never masked, even under a secret-sounding field name.
Tokenizer special tokens such as `"bos_token": "<|begin_of_text|>"` are left readable.

Design: [docs/design/2026-12-12-secret-redaction.md](design/2026-12-12-secret-redaction.md).
