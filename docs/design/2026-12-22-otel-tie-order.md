# Advisor OTLP import: ordering span events that share a timestamp

Date: 2026-12-22 · Scope: `backend/advisor/otel.py` (`spans_to_sessions`)

## Problem

`spans_to_sessions` turns each span into a start event and an end event, then sorts them by
`(ts, 0 if start else 1)`. At equal timestamps every start sorted ahead of every end. When a tool
span started at the exact nanosecond an LLM span ended (common once exporters round to µs or ms,
and for tools dispatched straight from a model response), the tool's start was placed *inside* the
LLM call. `build_trace` then recorded `ToolCall.llm_turn` as the number of model calls finished
*before* that one, so the tool was counted in the previous model turn. Parallel calls from one
response could land in two different turns when only one of them touched the boundary, which feeds
false `chatty_tool` and `serial_independent_calls` findings and skews per-turn metrics.

## Decision

Each event gets a sort key `(ts, rank, tiebreak, arrival)`:

| rank | event at this instant | tiebreak |
|------|-----------------------|----------|
| 0 | end of a span that started earlier | `-start` (inner span closes first) |
| 1 | start of any span | `-end` (longer span opens first) |
| 2 | end of a zero-length span | `-start` |

So, at one instant: what ends, ends; then what starts, starts; then instantaneous spans close after
they open. Arrival order breaks remaining ties so output stays deterministic.

## Trade-offs and assumptions

- Spans are treated as half-open intervals `[start, end)`. A span that truly overlapped by less than
  the exporter's clock resolution is now shown as sequential; that is the more common reading.
- A zero-length span that starts when another starts is shown nested in the longer one. `build_trace`
  pairs by name and call id, so this does not change turn counts.
- `backend/otlp.py` (`parse_otlp`) has the same `(ts, 0|1)` tie rule. It is left alone here because
  open PR #42 edits the lines right next to its sort; it should get the same key after #42 lands.

## Tests

`tests/test_otel_tie_order.py` (no FastAPI imports): event order at a shared boundary, turn count for a
tool starting at a model end, parallel tools sharing a turn, zero-length spans, nested and co-starting
spans. All six fail on `origin/main` and pass with the change.
