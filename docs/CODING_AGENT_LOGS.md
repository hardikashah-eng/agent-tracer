# Claude Code and Codex CLI logs

agent-tracer reads the session logs that Claude Code and the Codex CLI already write, so you
can open those runs in the debugger without adding any instrumentation.

```bash
python -m backend.importers                         # ~/.claude/projects and ~/.codex/sessions
python -m backend.importers ~/.claude/projects/-work-myapp --since 7
python -m backend.importers path/to/rollout.jsonl --dry-run --json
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

Design: [docs/design/2026-12-12-coding-agent-logs.md](design/2026-12-12-coding-agent-logs.md).
