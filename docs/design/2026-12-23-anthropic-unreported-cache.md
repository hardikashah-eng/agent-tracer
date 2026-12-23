# Anthropic usage: keep unreported cache counts absent

Date: 2026-12-23 · Area: SDK instrumentation, `backend/instrument/extract.py`

## Problem

`normalize_usage('anthropic', usage)` turned a missing or `None` `cache_read_input_tokens`,
`cache_creation_input_tokens` or `input_tokens` into `0`. The Anthropic SDK types both cache counts
as optional, and Anthropic-compatible gateways often omit them or send `null`. The trace then said
"0 cache reads" where the provider said nothing:

- the OTLP export (`otlp_export._usage`) emitted `gen_ai.usage.cache_read.input_tokens = 0`;
- the Harness Advisor's `read_usage` saw a reported `0`, so `LLMCall.cached_tokens` was `0`, not
  `None`. Open PR #151 makes the `cache_prefix_unstable` finding rely on exactly that difference
  ("reported 0" is flagged, "not reported" is not);
- a usage object with no counts at all became `{'input_tokens': 0, ...}` instead of no usage.

The OpenAI branch of the same function already leaves an unreported count out.

## Change

Each Anthropic count is kept only when it is a non-negative integer. `input_tokens` is the sum of
the reported parts; `cached_tokens` / `cache_read_input_tokens`, `cache_creation_input_tokens` and
`uncached_input_tokens` appear only when their source count was reported. A usage with nothing
reported returns `None`, as the OpenAI branch does. A reported `0` is kept as `0`.

## Trade-offs and assumptions

- When `input_tokens` is missing but a cache count is reported, `input_tokens` is the sum of what
  was reported (a lower bound). This is the same number the old code produced.
- `total_tokens` still counts unreported input as 0 when only `output_tokens` is reported, as before.
- The streaming `message_delta` fallback (no `message_start` usage) still fills zeros; that code is
  in open PR #84's hunk and is left alone.

## Follow-ups

- `backend/importers/claude_code.py` and `backend/advisor/metrics.py` have similar "missing → 0"
  spots; both files are touched by open PRs.
