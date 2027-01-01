# Parallel tool calls count as one model turn in the Harness Advisor

## Problem

The Harness Advisor gives each tool call an `llm_turn`: the number of model calls completed
before the tool started. `chatty_tool`, `serial_independent_calls` and the extra-turn estimate in
`duplicate_fetch` all compare these numbers, so a wrong count shows up as a wrong
recommendation.

`build_trace` counted completed model calls in event order. Imported coding-agent logs do not
always put a model call's `llm.after` before the tool calls it asked for:

- **Claude Code** writes one JSONL line per content block. A response with three `tool_use`
  blocks is three lines with the same `message.id` and timestamps a few milliseconds apart. The
  importer ends the model call at its last line, so the first two `tool.before` events come
  before `llm.after` and the third after it.
- **Codex** logs `function_call` items before the response's `token_count`, so every tool call
  comes before its own model call ends.

Reproduction on main: one Claude Code response that reads `a.py`, `b.py` and `c.py` in parallel
gets turns `[0, 0, 1]`, and the advisor reports *"3 calls to Read across 2 model turns with mostly
distinct arguments"* with the recommendation *"Move Read calls to code mode or a CLI"*. The agent
already did the right thing; the advice tells the user to fix a problem they do not have.

## Change

After pairing events, `build_trace` reads each tool's `parent_call_id` (top-level or in the
payload, as the importers, the SDK client and the OTLP receiver write it). When the parent is a
model call that completed, the tool's `llm_turn` becomes at least that call's position in
completion order. Tools without a parent, or whose parent never completed, keep the event-order
count.

The change is a separate pass after the main loop, so the call-pairing logic (and PR #57, which
edits it) is untouched.

## Trade-offs and assumptions

- **Parent links are trusted.** A tool whose `parent_call_id` names a later model call would be
  counted as running after it. Producers in this repo only set the parent to the call that
  requested the tool.
- **Codex counts shift by one.** Codex tool calls used to read one turn early (consistently), so
  relative comparisons were right; they now match the documented meaning of `llm_turn`.
- **The importers keep their timestamps.** Moving Claude Code `tool.before` to the end of the
  response would also fix the order, but it would change tool durations and the flame chart. The
  advisor reads the explicit parent link instead.

## Tests

`tests/test_parallel_tool_turns.py` (no FastAPI): parallel Claude Code reads share one turn and
raise no `chatty_tool` or `serial_independent_calls`; three reads in three responses are still
flagged; Codex calls count their own response; events without a parent keep the old count.
