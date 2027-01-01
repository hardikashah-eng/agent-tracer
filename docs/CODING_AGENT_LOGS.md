# Coding-agent logs: Claude Code, Codex CLI, Gemini CLI and Cursor

agent-tracer reads the session logs that Claude Code, the Codex CLI, the Gemini CLI and
Cursor already write, so you can open those runs in the debugger without adding any
instrumentation.

```bash
python -m backend.importers                         # ~/.claude/projects, ~/.codex/sessions, ~/.gemini/tmp
python -m backend.importers ~/.claude/projects/-work-myapp --since 7
python -m backend.importers path/to/rollout.jsonl --dry-run --json
python -m backend.importers run.stream.jsonl        # Gemini or Cursor CLI --output-format stream-json
python -m backend.importers --cursor-ide            # also Cursor's IDE chat store (undocumented, read-only)
uvicorn backend.main:app --port 8000                # then pick the sessions in the UI
```

Each Claude Code API response and each Codex model response becomes an LLM call with the
provider's token usage; each tool call becomes a child call with its arguments and outcome
(non-zero exit codes and `is_error` results are failures). The first prompt is the run's goal.
The flame chart, potential root-cause diagnosis, comparison and the Harness Advisor work on
imported sessions as on live ones.

- Re-running is cheap: unchanged files are skipped; a file that grew replaces its session.
- Thinking blocks, encrypted reasoning and system instructions are never imported. Text is
  kept as 2,000-character previews; still treat the trace store as sensitive.
- `CLAUDE_CONFIG_DIR` and `CODEX_HOME` are respected. Files are only read, never changed.
- Codex logs have no request start marker, so a model call is timed from the previous input
  to its `token_count` event.

- Every imported payload, error message and metadata value goes through the trace store's
  redaction (`AGENT_TRACER_REDACT`, see [REDACTION.md](REDACTION.md)) before it is stored.

## Gemini CLI

| What | Where | Imported as |
| --- | --- | --- |
| Session recordings | `~/.gemini/tmp/<project>/chats/session-*.jsonl` (subagents in `chats/<parent session>/*.jsonl`; `GEMINI_CLI_HOME` respected; `~/.cache/.gemini/tmp` under the macOS sandbox) | `gemini-cli`: one session each; read by default |
| Older recordings | `chats/session-*.json` (one JSON document) | `gemini-cli` |
| `/chat save <tag>` checkpoints | `~/.gemini/tmp/<project>/checkpoint-<tag>.json` | `gemini-checkpoint`: no timestamps or token counts in the file, so every event sits at the file time |
| Headless runs | `gemini -p "..." --output-format stream-json > run.jsonl` | `gemini-cli-stream` |

A recording is an append-only log in which a message is written again whenever it changes;
`$patch`, `$set` and `$rewindTo` lines edit, replace or rewind the conversation. agent-tracer
replays it the way Gemini CLI does (last record per message wins), so rewound turns are not
imported. Each `gemini` message is a model call (from the previous input to the message
time) with its `tokens` (`input` includes `cached`; `thoughts` count as output and as
`reasoning_tokens`); each tool call runs from when it was first scheduled to its final
record and is `tool.error` for `error` or `cancelled`. Edits that report a diff carry a
`file_edit` with the path and lines added and removed. `error` messages are `agent.error`; a
session that ends on one is `failed`. Thoughts are never imported, only their token count.

OpenTelemetry: Gemini CLI can also export telemetry (`telemetry.target`, `otlpEndpoint`,
`otlpProtocol`, `outfile`; traces need `telemetry.traces: true`). agent-tracer's
`POST /api/external/otlp` takes OTLP/JSON, but Gemini CLI's HTTP exporter posts to
`<endpoint>/v1/traces` and names its spans `llm_call` and `tool_call`, which the OTLP
importer does not map yet, and `outfile` is not OTLP/JSON. Use the session recordings for now;
the follow-up is in the design doc.

## Cursor

| What | Where | Imported as |
| --- | --- | --- |
| Cursor CLI runs | `cursor-agent -p "..." --output-format stream-json > run.jsonl` | `cursor-cli` |
| Cursor IDE agent chats | `state.vscdb` in Cursor's `User/globalStorage` (macOS `~/Library/Application Support/Cursor`, Linux `~/.config/Cursor`, Windows `%APPDATA%\Cursor`) | `cursor-ide`: one session per chat; only with `--cursor-ide` or when you pass the file |

- stream-json lines have no timestamps: events are spread over the run's `duration_ms` in
  file order, and the session's `timing` metadata says so. If a line carries `timestamp_ms`
  or `timestamp`, that is used instead. Shell calls with a non-zero `exitCode`, and
  `error`/`rejected` results, are tool failures.
- **The IDE store is undocumented.** It is Cursor's private SQLite database, not an export
  format, and can change in any release. agent-tracer opens it read-only, reads only the
  `cursorDiskKV` rows for agent chats, and skips (and counts) any chat whose storage version
  (`_v`) or shape it does not know. `AGENT_TRACER_CURSOR_ANY_SCHEMA=1` tries them anyway. If
  Cursor holds a lock on the file, close Cursor or copy the file and import the copy.
- Chats exported to Markdown from Cursor are not imported.

Design: [docs/design/2026-12-12-coding-agent-logs.md](design/2026-12-12-coding-agent-logs.md),
[docs/design/2026-12-21-cursor-gemini-importers.md](design/2026-12-21-cursor-gemini-importers.md).
