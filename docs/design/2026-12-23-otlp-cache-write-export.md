# OTLP export keeps prompt-cache write tokens

Date: 2026-12-23

## Problem

Every way a session gets into Agent Tracer keeps Anthropic prompt-cache writes as
`usage.cache_creation_input_tokens`: the Claude Code importer, the SDK
auto-instrumentation and the OTLP importer (which reads
`gen_ai.usage.cache_creation.input_tokens`). The OTLP exporter wrote input, output,
cache-read and reasoning counts, but not cache writes. So:

- a backend that reads the export (Langfuse, Phoenix, Tempo, a Collector) never saw
  cache-write tokens, the most expensive input tokens on Anthropic models;
- exporting a session and loading the file back with `POST /api/external/otlp`
  dropped them, so the round trip the export docs promise lost data.

## Change

`otlp_export._usage` adds `gen_ai.usage.cache_creation.input_tokens`, read from
`cache_creation_input_tokens` (what the repository stores), then
`cache_write_input_tokens` and `cache_write`. The value goes through the same `_num`
check as the other counts, so negative, boolean, non-finite and string values are
left out, and a missing count adds no attribute. `docs/OTLP_EXPORT.md` lists it.

## Trade-offs and assumptions

- The attribute name matches the one the importer already reads; it follows the
  OpenTelemetry GenAI naming used for `cache_read`.
- `gen_ai.usage.input_tokens` stays the full input count (fresh + cache read + cache
  write), as stored by the importers. Raw Anthropic usage logged by hand, whose
  `input_tokens` leaves out cache tokens, is exported as is; that is unchanged.
- The two extra aliases match the ones an open usage-pricing change reads, so both
  modules accept the same names.

## Not done

- No 5-minute or 1-hour cache-write split: the stored usage has only the total.
- The OTLP importer still reads reasoning tokens only from the OpenInference key,
  not from `gen_ai.usage.reasoning.output_tokens`, which the exporter writes.
