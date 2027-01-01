# Read Claude Code and Codex CLI logs with no code change

Date: 2026-12-12 · Status: proposed · Roadmap: Month 1, "`agent-tracer open ~/.claude/projects` reads Claude Code and Codex logs with no code change"

## Problem

agent-tracer only sees runs that were instrumented for it (its own event API, the
in-process tracer, or OTLP GenAI spans). The agents most developers run every day, Claude
Code and the Codex CLI, already write complete session logs to disk, but agent-tracer
cannot read them. That makes the first trace depend on writing integration code.

## Goal and competitive gap

Goal: the best tracing and analysis tool for developers on their laptops.

- CodeBurn reads dozens of coding agents' local logs, including Codex rollouts
  (https://github.com/getagentseal/codeburn, provider notes:
  https://raw.githubusercontent.com/getagentseal/codeburn/main/docs/providers/codex.md),
  but reports cost totals only.
- Langfuse, Arize Phoenix and LangSmith need an SDK or an OpenTelemetry exporter in the
  agent; none opens the logs Claude Code or Codex already wrote.
- agent-tracer can show these runs **step by step**: the flame chart, root-cause hints,
  goal anchoring and the cross-session Harness Advisor all work on imported sessions.
  That is "step-level causes, not only totals" from the roadmap's CodeBurn row.

## Goals

- `python -m backend.importers` imports `~/.claude/projects` and `~/.codex/sessions`
  (`CLAUDE_CONFIG_DIR`, `CODEX_HOME` respected); any file or directory can be passed.
- Model calls with provider usage, tool calls with arguments and outcome, parent links from
  tool to model call, the user's first prompt as the session goal, compaction markers.
- Idempotent: stable session IDs; unchanged files are skipped by size and mtime.
- Bounded and private by default: thinking blocks, encrypted reasoning and system
  instructions are never imported; text is kept as 2,000-character previews.

## Non-goals

- Live tailing of a running session (follow-up; the importer is already incremental).
- An HTTP endpoint that reads server-side paths: the API has no auth, so path import stays a CLI.
- Other agents (Cursor, Gemini CLI, OpenCode); the parser registry makes them small additions.

## Design

```mermaid
flowchart LR
    files["~/.claude/projects/**.jsonl<br/>~/.codex/sessions/**/rollout-*.jsonl"] --> discover["discover()<br/>sniff first 25 lines"]
    discover --> cc["claude_code.parse()"]
    discover --> cx["codex.parse()"]
    cc --> tl["Timeline<br/>(ts order, file order on ties)"]
    cx --> tl
    tl --> imp["import_paths()<br/>skip unchanged fingerprint"]
    imp --> tracer["Tracer.import_recorded()<br/>stable IDs, replace on change"]
    tracer --> ui["flame chart, diagnosis,<br/>Harness Advisor, compare"]
```

Mapping, Claude Code (one JSON record per line):

| Log | agent-tracer event |
| --- | --- |
| first real user prompt | `agent.start` with `goal`; later prompts `user.message` |
| assistant lines sharing `message.id` | one `llm.before`/`llm.after`, `call_id` = message id; usage merged, not summed |
| `tool_use` block | `tool.before`, `parent_call_id` = message id |
| `tool_result` (`is_error`) | `tool.after` or `tool.error` with a bounded `result` preview |
| text beside `tool_result` in one user record | `user.message` placed after the result it follows |
| `[Request interrupted by user…]` text | `turn.aborted` (never the goal) |
| `isCompactSummary` | `context.compacted` |
| `isSidechain` | `sidechain: true` on the call |

Anthropic usage is normalized so cached tokens are a subset of input, as the UI and the
advisor expect: `input_tokens = input + cache_read + cache_creation`.

Codex rollouts log no request boundary, so a model call spans from the last input (user
message, tool output or previous response) to the next `token_count` event, whose
`last_token_usage` is that call's usage. Identical repeated `token_count` events are skipped
(the double-count pitfall CodeBurn documents). Tool outputs with a non-zero exit code
(`metadata.exit_code` or an `Exit code: N` prefix) become `tool.error`. A response with no
`token_count` ends at its last item, so tool run time is never billed to the model.

`Tracer.import_recorded()` is a new method (beside `import_timelines`, which mints random
IDs for OTLP batches) that stores finished sessions under caller-chosen IDs and sets
`recorded_at` to the last event time so retention applies to log age.

## Alternatives considered

- Convert logs to OTLP and reuse the OTLP importer: the OTLP importer is metadata-only by
  design and would drop tool arguments, outcomes and usage that make these logs valuable.
- Hook-based capture (Claude Code hooks posting events live): needs setup in each project;
  a follow-up for live sessions, not a replacement for reading history.

## Testing

`tests/test_coding_agent_import.py` (20 tests) on hand-written fixtures modelled on the
published formats: split assistant messages, cache usage, tool errors, unanswered tools,
sidechains, compaction, thinking never imported; Codex duplicate `token_count`, exit codes,
custom tools, aborted turns, missing `token_count`; discovery, `--since`, env paths,
idempotent re-import and replacement after a file grows, SQLite persistence, dry run,
limit, CLI output, and that imported sessions feed the advisor and diagnosis unchanged.
Full suite: 143 passed (3.13 and 3.10).

## Risks and follow-ups

- Both log formats are undocumented and change between releases; unknown record types are
  ignored and malformed lines are counted in `metadata.skipped_lines`, not fatal.
- Previews can still hold secrets typed into a terminal; apply the redaction PR's filter in
  `import_recorded` once both merge.
- Wire `agent-tracer open PATH` (one-command PR) to `import_paths`, then watch files for live sessions.
