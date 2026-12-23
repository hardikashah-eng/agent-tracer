# Cache finding only from reported cache reads

Date: 2026-12-23 · Area: Harness Advisor, `backend/advisor/detectors.py`

## Problem

`cache_prefix_unstable` computed its ratio as `(cached_input_tokens or 0) / reported_input_tokens`
over every turn. When the provider never reports a cache-read field (OTel GenAI spans without
`gen_ai.usage.cache_read.input_tokens`, many self-hosted servers), every turn's `cached_tokens` is
`None`, the ratio became 0, and, with no prompt snapshot (so "prefix stability is not instrumented"),
the advisor emitted *"Only 0% of input tokens were cache reads"* and a **Stabilise the cached prompt
prefix** recommendation with token savings — while the summary for the same report showed the
cache-read ratio as n/a. A trace where only some turns carried the field was diluted the same way.

## Change

The detector uses only LLM calls that reported both input tokens and a cache-read count
(`cached_tokens is not None`, so a reported 0 still counts). No such calls → no finding. Otherwise the
ratio is cached / input over those calls. The finding's metrics gain `turns_with_cache_data`.

The reader side already keeps the distinction: `model.read_usage` and `otel._first` return `None`
for a missing field and `0` for a reported 0; the Codex and Claude Code importers and the SDK
instrumentation always report the field.

## Trade-offs and assumptions

- A trace with no cache data now gets no cache recommendation at all. We may miss a real
  "caching is not configured" case, but the advisor cannot tell that from "the exporter drops the
  field", and a confident false claim is worse than silence.
- Mixed traces are judged on the reporting turns only; the 4-turn minimum still counts all turns.
- The session summary's own n/a-vs-0% handling (`cache_read_ratio`) is left to open PR #111.

## Follow-ups

- `metrics.session_metrics` treats a missing cache count as 0 when computing `uncached_input_tokens`
  (the primary metric for verifying this recommendation); harmless now that the finding needs
  reported data, but worth aligning.
