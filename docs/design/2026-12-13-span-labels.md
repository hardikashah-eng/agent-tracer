# Human labels on sessions, calls and events

## Problem

A developer who finds the bad step in a run has nowhere to write it down. The judgement
("this search call was wrong", "root cause: bad tool arguments", "quality 2/5") stays in their
head or a chat message, so it cannot be counted, shared, turned into a regression set or used
to check the Harness Advisor and the diagnosis rules.

## Goal and competitive gap

- Langfuse: scores via the UI on traces and observations, plus annotation queues
  (<https://langfuse.com/docs/evaluation/evaluation-methods/annotation>,
  <https://langfuse.com/docs/evaluation/evaluation-methods/annotation-queues>).
- Arize Phoenix: human annotations on spans, readable by its MCP server
  (<https://arize.com/blog/phoenix-mcp-sql-code-mode/>).
- LangSmith: feedback on runs and annotation queues.
- All of these need their server and an account. Agent Tracer can offer the same core —
  label a span while debugging, export the labels — on a laptop with no setup, inside the
  live debugger.

## Goals

- Labels on a session, a call or an event; boolean, numeric or categorical values; comment
  and author.
- Stored next to the trace without editing events; list, delete, summarise, export JSONL.
- A Labels tab in the flame-chart drawer (main debugger and sidecar).

## Non-goals

- Annotation queues, label schemas/configs, reviewer assignment, inter-rater agreement.
- Authentication (month 3 team mode).
- Feeding labels into the advisor or diagnosis (follow-up once labels exist).

## Design

`backend/labels.py`: `validate` (name pattern, value type, length limits), `resolve_target`
(checks the seq or call ID exists in the session and records its kind and name),
`make_label`, `SQLiteLabels` (table `labels` in the trace store's SQLite file, indexed by
session), `summarize` and `export_rows` (joins the labelled events for duration and kinds).
`backend/main.py` adds the five routes. The UI adds `SpanLabels.jsx` and `labels.js`
(value parsing), and passes `sid`/`api` from the debugger and sidecar through `FlameChart`
to `SpanDetails`.

```mermaid
flowchart LR
    ui[Flame chart drawer: Labels tab] -- POST/GET/DELETE --> api[/api/sessions/id/labels/]
    api --> v[validate + resolve_target]
    v --> t[(labels table, same SQLite file)]
    t --> s[/api/labels?format=summary/]
    t --> j[/api/labels?format=jsonl/ and python -m backend.labels export/]
    j --> ds[regression set / eval dataset]
```

## Alternatives

- Store labels inside the session body: simpler reads, but every label would rewrite the trace
  and race with live event writes.
- Free-form JSON values: flexible, but summaries need types; three types cover Langfuse's
  boolean, numeric and categorical scores.

## Testing

`tests/test_labels.py`: value types and rejections, targets (session, event, call, missing,
both), store list/delete/orphan cleanup, summary per type, export join, all API routes with
error codes, and the CLI. `frontend/src/labels.test.js`: value parsing, request building,
display text. The frontend production build compiles the new tab.

## Risks

- Unauthenticated writes on a shared network: same as the existing API; documented.
- Orphaned labels after retention: removed lazily by `GET /api/labels`.
