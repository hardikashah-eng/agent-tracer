# Advisor tool scorecard: flag tools named by server-level findings

Date: 2026-12-24 · Status: proposed · Type: bug fix

## Problem

The Harness Advisor's tool scorecard has a **Flags** column (Markdown report, HTML report
and the UI's sortable table, which sorts by flags by default). `_tool_scorecard` in
`backend/advisor/__init__.py` keyed flags by each finding's `tool` field. Three detectors
put a *server* name there, not a tool name:

- `chatty_tool` merges chatty tools per server (`tool: 'bitbucket'`),
- `dead_schema` groups unused schemas per server (`tool: 'jira'`),
- `protocol_overhead` reports per server (`tool: 'remote'`).

Scorecard rows are per tool, so those flags never matched a row. The tools behind the
top recommendations showed an empty Flags cell and did not sort to the top. The bundled
sample report shows it: every unused `jira_*` and `confluence_*` schema has no
`dead_schema` flag.

## Fix

Each of those findings already lists the affected tools in `metrics['tools']`. When a
finding has a `tool` and a non-empty `metrics['tools']` list, flag each listed tool;
otherwise keep flagging `tool` as before. Tool-level findings (`duplicate_fetch`,
`failure_loop`, `large_low_use_result`, `high_error_rate`, `tool_selection`) are
unchanged.

## Trade-offs and assumptions

- `serial_independent_calls` has `tool: None` (a harness-level finding) and stays
  unflagged, as before, although its metrics list tools. Flagging those would change what
  the column means; left for a separate decision.
- `dead_schema` flags only the unused tools on the server, not the used ones, because
  `metrics['tools']` lists only the unused ones.
- No report schema change: `flags` stays a sorted list of detector names per tool.

## Tests

`tests/test_advisor_scorecard_flags.py` (no FastAPI) covers chatty, dead-schema and
protocol-overhead flags plus an unchanged per-tool flag; all three tests fail on main.

## Follow-up

`docs/samples/advisor-report.md` and `.html` were generated before this fix and still
show the empty flags; regenerate them once open PRs that touch the samples land.
