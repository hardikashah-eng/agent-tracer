# Price prompt-cache writes at their own rate

Date: 2026-12-21 · Status: proposed · Area: `backend/usage.py`

## Problem

`usage.infer_cost` split input tokens into cache reads (`cached_input`) and
everything else (`input`). Cache writes (`cache_creation_input_tokens`, which the
Claude Code importer, the SDK auto-instrumentation and the OTLP importer all keep)
were billed at the plain input rate, and the price table had no key for them.
Providers such as Anthropic charge a premium for cache writes (1.25x base input
for 5-minute writes, 2x for 1-hour writes), so inferred cost for cache-heavy
agent sessions was too low.

## Change

- `call_usage` adds `cache_write`, read from `cache_write`,
  `cache_write_input_tokens` or `cache_creation_input_tokens`.
- New optional price key `cache_write_input` (top level and per tier), validated
  like `cached_input`.
- `infer_cost` charges `min(cache_write, input - cached)` tokens at
  `cache_write_input`, falling back to `input` when the key is absent.

## Decisions

- **Fallback is the input rate**, so existing price tables give the same numbers
  as before. agent-tracer ships no provider prices; adding a 1.25x default would
  be wrong for providers without a write premium.
- **Writes are a subset of input**, matching the repo's convention for cache
  reads and the importers, which fold reads and writes into `input_tokens`.
  Writes are clamped so reads plus writes never exceed input.
- **One write rate per model.** 5-minute and 1-hour writes differ in price, but
  the importers keep only the combined count, so a split rate would have nothing
  to read yet.
- Per-bucket token totals are unchanged (no `cache_write_input_tokens` column),
  to keep out of the lines open PR #64 edits.

## Follow-ups

- Keep Anthropic's `cache_creation.ephemeral_5m_input_tokens` /
  `ephemeral_1h_input_tokens` in the importers and add `cache_write_1h_input`.
- Show cache-write tokens in the usage report tables.
- The OTLP exporter does not write `gen_ai.usage.cache_creation.input_tokens`.
