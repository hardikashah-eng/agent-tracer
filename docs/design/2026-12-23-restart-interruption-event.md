# Restart: record why a session ended

## Problem

When the server starts, `Tracer.__init__` reloads every stored session and sets any session that
was not finished (`created`, `running`, `paused`) to `interrupted`. It recorded no event. The
timeline's last entry was whatever happened before the crash (often a `tool.before`), nothing said
the server had restarted, and the flame chart kept the agent span and any open call spans
"Awaiting completion; details update as events arrive." although no event can arrive.

## Change

`Tracer.close_interrupted(session)` in `backend/tracer.py` runs for each such session on load and appends:

- one `llm.incomplete` / `tool.incomplete` per call still open, with the call's `call_id`,
  `name` and `parent_call_id`;
- one `agent.interrupted`, named after the open `agent.start` (else `agent-tracer`), with
  `payload.reason = "server_restart"`, `payload.status_before_restart` and a plain message.

These are the event kinds the Claude Code and Codex importers already write for a session that
stopped mid-call, so usage, OTLP export, the advisor and the flame chart (with open PR #143)
already treat them as completions. The events are persisted with the status change, so a later
restart sees a terminal session and adds nothing.

## Trade-offs and assumptions

- **Timestamp.** The events carry the last recorded timestamp, not the restart time. The real
  stop time is unknown; a restart-time stamp would stretch the trace (and the flame chart's
  scale) by the whole downtime and push `recorded_at` forward, delaying retention. The
  restart is identified by `reason`, not by the time.
- **Pairing.** Open calls are paired by `call_id` only. If a family/name group has a completion
  without a `call_id` (the tracer could not pair it), no call in that group is marked, rather than
  guessing which one finished.
- **Not redacted.** The appended payloads hold only tracer-written fields, so they skip redaction.
- **Agent span closing.** On `main`, `flame.js` still lists `agent.interrupted` and `*.incomplete`
  as markers; PR #143 makes them close spans. The timeline entry is visible either way.
- Readers that open the database directly (CLI, trace MCP, overview) still see `running` for such a
  session until the server restarts, as before.
