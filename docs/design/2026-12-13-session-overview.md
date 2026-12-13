# Session overview: one-line summaries of recent runs

## Problem

`GET /api/sessions` returns only an ID, status and event count per session, and the debugger's
session picker shows the same. After a few dozen runs a developer cannot tell which run failed,
on what, how long it took or what it cost, without opening each one. There is no command-line
way to ask "what happened in my last runs?".

## Goal and competitive gap

- Langfuse groups traces into sessions with a table of duration, cost, tokens and scores, and
  filters by status and metadata: <https://langfuse.com/docs/observability/features/sessions>.
- AgentOps' session view summarises each agent run (duration, LLM and tool calls, errors,
  cost): <https://docs.agentops.ai/v2/usage/dashboard-info>.
- LangSmith groups runs into threads with summary statistics.
- All three are web dashboards behind a server. Agent Tracer can give the same summary on a
  laptop in one terminal command, plus an API the UI can use, with a plain-language headline
  per run.

## Goals

- Per-session row: status, goal, times, duration, calls, models, top tools, errors with the
  first one, unfinished calls, last event, reported tokens and cost, and a headline sentence.
- Filters: status (repeatable), text, had errors, started since; newest first; limit.
- CLI table, Markdown (for PR comments and notes) and JSON; `GET /api/overview`.

## Non-goals

- LLM-written summaries (a later, opt-in step; the deterministic headline needs no key).
- Price inference (handled separately; this view shows only reported `cost_usd`).
- Changing the session picker UI in this PR.

## Design

`backend/overview.py`: `summarize_session` walks the events once, counting calls with
`Counter`, using the advisor's `read_usage` for token aliases, pairing starts and completions
by call ID to count unfinished calls, and building `headline`. `overview` filters, sorts by
start time and counts per status. `to_table` and `to_markdown` render; `main` is the CLI.

```mermaid
flowchart LR
    db[(sessions)] --> s[summarize_session per run]
    s --> f[filter: status, q, errors, since]
    f --> o[newest first, limit]
    o --> cli[python -m backend.overview: table / md / json]
    o --> api[/GET /api/overview/]
```

## Alternatives

- Extend `GET /api/sessions` in place: would change a response the UI already depends on;
  a separate route is additive.
- Precompute summaries on write: faster for big stores, but touches the tracer's hot path
  (and open PRs editing it); computing on read is fine for laptop-scale stores.

## Testing

`tests/test_overview.py`: a failed run (goal, durations, counts, top tools, first error with
whitespace normalised, unfinished calls, tokens, cost, headline), a running run and an empty
run, duration formatting, every filter and the limit, table and Markdown output, the API with
repeated `status` and validation, and the CLI against a SQLite file.

## Risks

- Reading every session per request is O(events); acceptable now, revisit with Postgres or
  ClickHouse storage (month 3).
- Headlines are templates, not judgements; they never claim a root cause.
