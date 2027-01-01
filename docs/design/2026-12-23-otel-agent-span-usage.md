# Advisor OTel reader: agent spans are not model turns

Date: 2026-12-23 · Status: proposed

## Problem

`backend/advisor/otel.py` treats any span with `gen_ai.usage.input_tokens` as a model call.
The OpenTelemetry GenAI agent conventions put `gen_ai.usage.*` on `invoke_agent` spans as the
total of the model calls under them (Pydantic AI's agent-run span does the same). The advisor
then counts that total as one more model turn, on top of the child `chat` spans, so for an agent
trace it reports roughly twice the input and output tokens, one extra LLM turn per agent span, and
skewed `context_dominance`, `cache_prefix_unstable` and recoverable-token figures.

The inspection importer (`backend/otlp.py`) already maps `invoke_agent` and `create_agent` to
`agent`, so the two OTel readers disagree on the same export.

## Change

Skip spans whose `gen_ai.operation.name` is `invoke_agent` or `create_agent` in
`spans_to_sessions`. They are never tool calls in the advisor's model (the tool branch already
requires no operation or `execute_tool`), so skipping them only removes the double count.

## Trade-offs and assumptions

- An agent span that is the *only* source of usage (no child `chat` spans exported) now
  contributes no tokens. That under-reports instead of double-counting; the GenAI conventions
  expect model calls as their own spans, so this case should be rare.
- `embeddings` spans with usage are still counted as model turns, unchanged; whether they belong
  in the turn budget is a separate decision.
- OpenInference `AGENT` spans were already ignored unless they carried `gen_ai.usage.input_tokens`
  without an operation name, which this change does not touch.
