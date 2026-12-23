# OTLP import reads the GenAI reasoning-token attribute

Date: 2026-12-23. Status: implemented.

## Problem

`backend/otlp_export.py` writes reasoning tokens as `gen_ai.usage.reasoning.output_tokens`, but the
importer (`backend/otlp.py`, used by `POST /api/external/otlp`) read reasoning only from the
OpenInference key `llm.token_count.completion_details.reasoning`. A trace exported by agent-tracer and
loaded back, or a trace from another producer that uses the GenAI attribute name, lost its reasoning
tokens, so usage summaries (`backend/usage.py` reads `reasoning_tokens`) undercounted them.

## Change

`USAGE_KEYS` now lists `gen_ai.usage.reasoning.output_tokens` first and the OpenInference key second,
the same GenAI-then-OpenInference order the other usage fields already use. The existing `_count`
validation (non-negative integer below 10^12) applies to both keys; an invalid GenAI value falls back
to the OpenInference value, and with neither present no count is invented.

## Trade-offs and assumptions

- Assumes `gen_ai.usage.reasoning.output_tokens` is the GenAI name to accept, because it is the name
  this repo's exporter already writes (documented in `docs/OTLP_EXPORT.md`). If the upstream OTel
  GenAI conventions settle on a different spelling, add it to the same tuple.
- When a span carries both keys, the GenAI value wins, matching the other usage fields.
- The Harness Advisor's separate OTel reader (`backend/advisor/otel.py`) does not read reasoning at all;
  that is out of scope here.

## Tests

`tests/test_otlp_reasoning_import.py` (no FastAPI needed): export-then-parse round trip, the GenAI
attribute alone, precedence when both keys are set, invalid-value fallback and no invented count.
Three of the four fail on `origin/main`.
