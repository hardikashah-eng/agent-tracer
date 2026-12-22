# Redact coding-agent log imports before they are stored

Date: 2026-12-22 · Status: implemented

## Problem

`docs/REDACTION.md` promises that every event payload and session metadata value is redacted
before it reaches SQLite, the API or the WebSocket. Three ingest paths honoured that
(`Tracer.emit`, `Tracer.create`, `Tracer.import_timelines`), but `Tracer.import_recorded`, which
`python -m backend.importers` uses for Claude Code and Codex CLI logs, copied events and metadata
as read. Those logs routinely hold keys pasted into prompts, `Authorization` headers in shell
commands and credentials echoed in failing tool output, so they were stored and served in clear
text even under the default `secrets` mode.

## Change

- `Tracer.import_recorded` runs `redact_events` on the events and `redact_value` on the metadata
  with the tracer's configured mode, like `import_timelines`.
- `redact_events` also redacts an event's `error` object. Importers put the failing tool output
  into `error.message`; before this change only `payload` was scanned. OTLP imports get the same
  coverage for free.
- `metadata.source_fingerprint` (`size:mtime_ns`) is restored after redaction. Under `strict`
  mode its digits could pass the Luhn check and be masked as a card number, which would make every
  re-run re-import the file instead of skipping it.

## Trade-offs

- Redaction is one-way: a session imported before this change keeps its clear text until the file
  changes or is re-imported after deleting the session. Re-running the importer does not rewrite
  unchanged files, by design (fingerprint skip).
- `metadata.path` and `title` are redacted like any other metadata. In `strict` mode an e-mail or
  IP address in a log path is masked in the stored path; the importer still reads the real file.
- Pattern-based redaction limits from `REDACTION.md` still apply.
