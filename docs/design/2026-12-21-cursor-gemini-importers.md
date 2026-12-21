# Gemini CLI and Cursor log importers

Date: 2026-12-21 · Status: proposed · Backlog: TRC-14 (P1, "Mar: Multi-agent traces")

## Problem

agent-tracer reads Claude Code and Codex CLI logs with no code change
([2026-12-12-coding-agent-logs.md](2026-12-12-coding-agent-logs.md)), but developers who run
Gemini CLI or Cursor have to instrument something before they see a single trace. Both tools
already keep the run on disk or can print it as JSON Lines.

## Backlog item and goal

TRC-14: "Cursor and Gemini CLI log importers". Turn Gemini CLI session logs and checkpoints,
and Cursor agent chat history, into agent-tracer sessions: prompts, model turns, tool calls
with arguments and results, file edits, errors, timing and tokens where the log has them.

Repo goal: the best tracing and analysis tool for developers, on laptops or in the cloud. A
developer who uses three agents should open all of them in one flame chart, one diagnosis and
one Harness Advisor report.

## Goals

- `python -m backend.importers` also reads `~/.gemini/tmp` by default (`GEMINI_CLI_HOME`
  respected) and any Gemini or Cursor file or directory passed to it.
- Same session shape as the Claude Code and Codex importers: `agent.start` with the first
  prompt as goal, `llm.before`/`llm.after` with normalized usage, `tool.before` and
  `tool.after`/`tool.error`/`tool.incomplete` with the model call as parent, a final
  `agent.completed|failed|cancelled|interrupted`.
- File edits carry a content-free `file_edit` (path, lines added and removed) when the log
  reports one.
- Stable session IDs, skip unchanged files, replace a session whose file grew.
- Private by default: thoughts never imported, bounded previews, and every payload, error
  message and metadata value redacted with `backend/redact.py` before it is stored. This
  also closes the follow-up the 2026-12-12 design left open for Claude Code and Codex imports.

## Non-goals

- Live tailing of a running agent (TRC-32 recorders, below).
- An HTTP endpoint that reads server-side paths: the API has no authentication, so path
  import stays a CLI, as for the existing importers.
- Cursor's cloud ("background") agents and team dashboards; Markdown chat exports.
- Writing to any agent's files or databases.

## Sources and confirmed formats

Gemini CLI, read from github.com/google-gemini/gemini-cli at `main` (84cf74b, 2026-12-21):

| Fact | Source |
| --- | --- |
| Recordings at `<runtime dir>/tmp/<project id>/chats/session-<ISO minute>-<8 chars of id>.jsonl`; subagents at `chats/<parent session>/<id>.jsonl`; old `.json` paths are renamed to `.jsonl` when rewritten | `packages/core/src/services/chatRecordingService.ts` |
| Runtime dir is `~/.gemini` (`GEMINI_CLI_HOME` overrides home), or `~/.cache/.gemini` under the macOS seatbelt sandbox | `packages/core/src/config/storage.ts`, `packages/core/src/utils/paths.ts` |
| Record types: metadata line (`sessionId`, `projectHash`, `startTime`, `lastUpdated`, `kind`, `subagentMetadata`), `MessageRecord` (`id`, `timestamp`, `type` user/gemini/info/error/warning, `content`; gemini adds `toolCalls`, `thoughts`, `tokens`, `model`), `$patch` (`id`, `content`, `toolCalls[].result`, `updates`, `removeIds`, `orderIds`), `$set`, `$rewindTo` | `packages/core/src/services/chatRecordingTypes.ts` |
| Loader semantics: later record with the same id replaces the earlier one; rewind deletes from that id on (everything when the id is unknown); malformed lines are ignored | `createJsonlRecordAccumulator` in `chatRecordingService.ts` |
| `tokens`: `input`=promptTokenCount, `output`=candidatesTokenCount, `cached`, `thoughts`, `tool`=toolUsePromptTokenCount, `total` | `recordMessageTokens` |
| A tool call is recorded `scheduled` with a timestamp when the response asks for it, then re-recorded on completion with a new timestamp, `status`, `result` (functionResponse parts) and `resultDisplay` (a `FileDiff` with `diffStat` for edits) | `geminiChat.ts` (`recordCompletedToolCalls`), `tools/tools.ts` |
| Tool statuses: validating, scheduled, error, success, executing, cancelled, awaiting_approval | `packages/core/src/scheduler/types.ts` |
| `/chat save <tag>` writes `checkpoint-<encoded tag>.json` = `{"history": Content[], "authType"}`, legacy bare `Content[]` | `packages/core/src/core/logger.ts` |
| Headless `--output-format stream-json` events: init, message (`delta`), tool_use, tool_result, error, result (`stats`) | `packages/core/src/output/types.ts`, `docs/cli/headless.md` |
| Telemetry: OTLP gRPC or HTTP (`<endpoint>/v1/traces`), or `outfile`; spans use `gen_ai.operation.name` values `llm_call`, `tool_call`, ...; detailed attributes need `telemetry.traces: true` | `packages/core/src/telemetry/sdk.ts`, `telemetry/constants.ts`, `docs/cli/telemetry.md` |

Cursor: the official docs (cursor.com/docs/cli/reference/output-format and
docs.cursor.com, found by web search) answered with a redirect to another vendor's domain
during this work, which was not followed. **No Cursor format was confirmed from a primary
source in this change.** The parsers follow the published stream-json shape as it is
commonly described (`system`/`init`, `user`, `assistant`, `tool_call` started/completed with
`call_id`, `result` with `duration_ms`), and the IDE store as community tools describe it
(`cursorDiskKV`, `composerData:<id>`, `bubbleId:<composer>:<bubble>`, `toolFormerData`,
`timingInfo`, `tokenCount`). Both parsers are written to fail closed (below). Re-check against
Cursor's docs before calling the Cursor half done.

## Design

```mermaid
flowchart LR
    gem["~/.gemini/tmp/**/chats/*.jsonl<br/>checkpoint-*.json, session-*.json"] --> discover
    streams["gemini / cursor-agent<br/>--output-format stream-json"] --> discover
    vscdb["Cursor state.vscdb<br/>(only with --cursor-ide or a path)"] --> discover
    discover["discover()<br/>sniff lines, documents, SQLite header"] --> parsers
    parsers["gemini.parse / parse_checkpoint / parse_stream<br/>cursor.parse / cursor.parse_all"] --> redact["redact_session()<br/>payloads, errors, metadata"]
    redact --> tracer["Tracer.import_recorded()<br/>stable IDs, replace on change"]
```

Registration: `backend/importers/__init__.py` keeps one registry. Line parsers
(`PARSERS`, sniffed in order on the first 25 lines) now include `gemini-cli`,
`gemini-cli-stream` and `cursor-cli`; document parsers declare `looks_like_document` and a
file-name prefix (`session-`, `checkpoint-`) so no other `*.json` is opened; `MULTI_PARSERS`
holds `cursor-ide`, which yields one session per chat from one database file and supplies its
own per-chat fingerprint (`lastUpdatedAt:bubble count`). The CLI gains `--cursor-ide`.
`backend/cli.py` and `backend/main.py` are unchanged.

Gemini recordings are replayed exactly as Gemini CLI loads them, so the imported run is the
one the user sees on `/resume`, not the raw edit history. Model-call timing follows the Codex
rule: a call runs from the previous input (prompt or last tool completion) to the message
time. Tool start is the first time the call id appears (scheduled), end is its final record.

Cursor stream-json carries no timestamps, so events are spread evenly across `duration_ms`
in file order and `metadata.timing` says it is approximate. The `llm.after` event of a
response is reserved when the response opens, so it sorts before the tools it calls.

Cursor IDE store, fail-closed rules: open with `mode=ro` (SQLite URI); never write; require
the SQLite header and a `cursorDiskKV(key, value)` table with `composerData:` rows; a chat is
imported only when its `_v` is in a known set and it has a header list or inline
conversation; anything else is counted as `unsupported` and reported by the CLI
(`AGENT_TRACER_CURSOR_ANY_SCHEMA=1` overrides). Bubbles are read by key, capped at 50,000 per
chat. The test asserts the database bytes and mtime are unchanged after import.

## Alternatives considered

- Gemini telemetry over OTLP: it would give real span timing, but it needs telemetry turned
  on before the run, the HTTP path and span names do not match agent-tracer's OTLP importer,
  and history already on disk would be lost. Kept as a follow-up.
- Gemini `logs.json`: prompts only; no model or tool data.
- Cursor Markdown export: meant for reading, manual per chat; not a log.
- Cursor CLI's own local chat store (`~/.cursor/chats`): undocumented binary store; stream-json
  is the published way to get the same run. Not read.
- Parsing the Cursor IDE store without a version gate: silent wrong traces after a Cursor
  update are worse than a counted skip.

## Testing

`tests/test_gemini_cursor_import.py` (35 tests) on synthetic, labelled fixtures in
`tests/fixtures/gemini_cursor/` and SQLite stores built in the tests: every event type per
format; re-appended messages, `$patch`, `$set` (with messages), `$rewindTo` (known and unknown
id), `removeIds`/`orderIds`; legacy JSON sessions; subagents; cancelled, failed and unfinished
tools; error messages; checkpoints with and without call ids; stream-json delta joining,
failures and cut-off runs; Cursor timestamps present and absent; unknown Cursor schema
skipped and overridable; non-Cursor SQLite and junk files rejected; read-only proof; malformed
and empty inputs; 9,000-line and 20,000-line logs, and the line cap; oversized documents;
determinism (parse twice, IDs stable, chats in key order); redaction in arguments, error
messages and under `strict` with idempotency kept; SQLite persistence; CLI output; and that
imported sessions feed `build_trace` and `diagnose`. The existing Claude Code and Codex tests
still pass (one now pins `GEMINI_CLI_HOME`).

## Risks

- **Undocumented formats.** Gemini's recording format is internal and already changed once
  (JSON to JSONL); Cursor's IDE store is private. Mitigations: unknown records are ignored,
  malformed lines are counted in `metadata.skipped_lines`, the Cursor store is version-gated,
  and fixtures pin today's shapes so a change shows up as a test to update.
- **Cursor formats unconfirmed here** (see Sources). Until checked against Cursor's docs, the
  Cursor half may miss fields or name tools differently.
- **Privacy.** These files hold prompts, code and command output, sometimes secrets. Import is
  local and read-only, previews are bounded, thoughts are dropped, redaction runs before
  storage (`AGENT_TRACER_REDACT=strict` for e-mail and IP masking), and the Cursor store is
  never read unless asked. Redaction is pattern-based and is not a guarantee.
- **Approximate timing** for Cursor stream-json and none for Gemini checkpoints; both are
  labelled in metadata so analyses that use durations can skip them.
- **Locking.** Reading `state.vscdb` while Cursor writes may fail with a lock error; that file
  is then counted as unreadable and the docs say to copy it first.

## Follow-ups

- Confirm the Cursor stream-json and IDE store fields against Cursor's docs and a real export;
  widen `KNOWN_COMPOSER_VERSIONS` only from evidence.
- Gemini OTLP: map `llm_call`/`tool_call` in `backend/otlp.py` and accept `/v1/traces`, so a
  Gemini run can stream into agent-tracer live.
- TRC-32 Codex/Cursor recorders: reuse these parsers incrementally (tail the Gemini JSONL and
  Codex rollout by offset; wrap `cursor-agent --output-format stream-json` and tee lines into
  `POST /api/external/events` as they arrive) so runs appear while they execute.
- Link Gemini subagent sessions to their parent call (`parent_session_id`, `parent_call_id`
  are stored) in the session view.
- Add `gemini-log` and `cursor-log` as Evidence Pack session sources once that schema settles.
