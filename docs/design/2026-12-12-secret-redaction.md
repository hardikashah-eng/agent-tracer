# Secret redaction on ingest

Date: 2026-12-12 · Status: proposed · Roadmap: Month 3 "team mode: … redaction", pulled forward because Month 1 makes capture effortless

## Problem

README: "no authentication, no redaction". Month 1 work makes capture effortless: reading
Claude Code and Codex logs, auto-instrumenting SDKs, importing OTLP. Those streams carry the
shell commands, tool outputs, headers and `.env` contents that coding agents touch every day,
so API keys and tokens land in `~/.agent-tracer/agent-tracer.sqlite3` and in every screen share
of the UI. A tracing tool developers can trust on a laptop has to mask them by default.

## Goal and competitive gap

- Langfuse offers client-side masking functions in its SDKs and server-side data masking for
  self-hosted deployments (https://langfuse.com/docs/observability/features/masking,
  https://langfuse.com/self-hosting/security/data-masking); users must write the mask function.
- Arize Phoenix and LangSmith offer options to hide inputs and outputs entirely, which removes
  the very data a debugger needs.
- agent-tracer: on by default, credential-shaped values only, so traces stay readable and
  debuggable while keys never reach disk.

## Goals

- Default-on redaction of common credential formats and secret-named fields, applied before
  persistence and broadcast for every ingestion path that goes through `Tracer`.
- Readable output: typed placeholders, contextual masking (`Bearer [REDACTED:…]`), code such as
  `password = os.environ["PW"]` left alone.
- `strict` mode for personal data; `off` for people who need raw payloads.
- Zero new dependencies, idempotent, never mutates the caller's data.

## Non-goals

- Guaranteed detection (entropy scanning, ML-based PII detection): high false-positive rates
  on code and hashes; maybe later as an opt-in.
- Encrypting the trace store or authentication (Month 3 team mode).
- Rewriting sessions already stored before this change.

## Design

```mermaid
flowchart LR
    ext["external ingest API"] --> emit
    inproc["in-process harness<br/>(tracer.emit, SDK wrappers)"] --> emit["Tracer.emit()"]
    otlp["OTLP import"] --> imp["Tracer.import_timelines()"]
    meta["session metadata"] --> create["Tracer.create()"]
    emit --> red["backend/redact.py<br/>redact_value()"]
    imp --> red
    create --> red
    red --> store[("SQLite")]
    red --> ws["WebSocket / API"]
```

- `backend/redact.py`: ordered pattern table (specific credential shapes, then contextual
  patterns that mask a capture group, then `strict`-only patterns and a Luhn-checked card
  matcher); secret field names and suffixes; `redact_value()` walks dicts and lists (depth cap 64),
  rebuilding containers and returning a count. Already-redacted text is skipped, so it is idempotent.
- `Tracer(redaction=…)` defaults to `AGENT_TRACER_REDACT` (`secrets`); an invalid value fails at
  start-up. `emit()` redacts the payload copy before computing call IDs, storing and broadcasting,
  and sets `event['redacted']` when anything was masked. `create()` redacts metadata.
  `import_timelines()` redacts imported events.

## Alternatives considered

- Redact in the UI only: secrets still on disk and in API responses.
- Redact at the storage layer: in-memory sessions and live WebSocket events would still carry them.
- A third-party scanner (detect-secrets, gitleaks rules): heavier dependency, tuned for source
  files; the pattern list here covers the formats agents leak most and is easy to extend.

## Testing

`tests/test_redact.py` (37 tests): every credential shape, PEM blocks, contextual masking
(Bearer, Basic, URL passwords, assignments, quoted literals, query strings), code and ordinary
text left alone (`max_tokens=`, `os.environ[...]`, JSON schema), strict mode (e-mail, IPv4, Luhn
cards vs. other long numbers), off mode, field names, non-mutation, idempotency, env
configuration, SQLite file bytes contain no secret, metadata, OTLP imports, the external API
responses, and deep nesting. Full suite 160 passed on Python 3.13 and 3.10.

## Risks and follow-ups

- False positives can hide a value a developer wanted to see; `off` mode is the escape hatch and
  the `redacted` count makes masking visible. A UI badge for redacted events is a follow-up.
- False negatives remain (custom token formats); allow user-supplied patterns via a file next.
- Apply the same filter to `Tracer.import_recorded()` once the coding-agent log importer merges,
  and to the advisor's LLM-judge excerpts (which have their own truncation and redaction today).
