# Query traces from your coding agent (MCP)

`backend.trace_mcp` is a read-only [MCP](https://modelcontextprotocol.io) server
over the Agent Tracer trace store. A coding agent (Claude Code, Codex, Cursor…)
can list its runs, read the failing steps, search payloads, run the root-cause
rules and compare a failing run with a passing one, without a browser.

```bash
# Claude Code, from the agent-tracer checkout
claude mcp add agent-tracer -- python3 -m backend.trace_mcp --db data/agent-tracer.sqlite3
```

Any MCP client:

```json
{"mcpServers": {"agent-tracer": {"command": "python3", "args": ["-m", "backend.trace_mcp"],
  "env": {"PYTHONPATH": "/path/to/agent-tracer", "AGENT_TRACER_DB": "/path/to/agent-tracer.sqlite3"}}}}
```

Try a tool without a client: `python -m backend.trace_mcp --db data/agent-tracer.sqlite3 --call find_errors`.

| Tool | What it returns |
|---|---|
| `list_sessions` | Sessions newest first: status, duration, model and tool calls, error count; filter by `status` or `metadata_contains` |
| `get_session` | Goal, event counts by kind, tools and models called, every error with its `seq` |
| `get_events` | Events filtered by `kind`/`name` globs, paged with `from_seq`, payloads cut to `max_payload_chars` |
| `search_events` | Case-insensitive text search in names and payloads, with excerpts |
| `find_errors` | Failed events across sessions with the preceding event, and the most frequent failing names |
| `diagnose_session` | The local root-cause rules (`/api/sessions/{id}/diagnosis`) |
| `compare_sessions` | Step-aligned differences between two runs, first divergence first |

Session IDs can be shortened to a unique prefix.

## Safety and limits

- The database is opened with SQLite `mode=ro` on each call: the server can never
  change or delete a trace, and it sees new events while the API server runs.
- Answers are cut at 40,000 characters and payloads at `max_payload_chars`, so a
  large trace does not flood the agent's context.
- Payloads can contain prompts and tool output. The server only runs over stdio
  for the local user; it opens no port and has no authentication.
- Analysis sessions (paired trials, interventions) are hidden.
