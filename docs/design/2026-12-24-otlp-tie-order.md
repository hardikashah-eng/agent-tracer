# OTLP import: order steps that share a timestamp

Date: 2026-12-24 · Scope: `backend/otlp.py` (`parse_otlp`, new `_timeline_order`) · Status: proposed

## Problem

`parse_otlp` turns each span into a `.before` and an end record and sorted them by
`(timestamp, start-before-end)`. Exporters that round to milliseconds (and converters
from other formats) often give a tool the same start timestamp as the end of the model
call that asked for it, and a parent the same start or end as its child. At such a tie:

- a span that starts sorted before a span that ends, so a tool started before its model
  call finished (`tool.before search` at seq 3, `llm.after` at seq 4);
- two starts, or two ends, kept the batch's order. SDKs export children before their
  parent, so a child started before its parent, and when a parent listed first failed on
  the same timestamp as its child, the parent's error came first.

Users see this in the execution timeline, in the overview headline (`first in <name>`
names the parent rather than the step that failed), and in the Harness Advisor over an
imported session: `build_trace` gives each tool the number of model turns finished
before it started, so the tool lands one turn early. When only some tools tie, two calls
made in different turns look like one turn, and `duplicate_fetch` / `chatty_tool` /
`serial_independent_calls` count fewer turns.

## Change

Timestamps still decide first. At one timestamp:

1. spans that ran for a while end, children before parents;
2. spans start, parents before children;
3. spans that took no time, or never finished (`.incomplete`), end, children before
   parents. A span that ends on the timestamp one of its descendants starts is treated
   the same way, so it closes after that descendant.

Depth is the span's nesting among imported spans (after structural spans collapse into
their parent, as `parent_call_id` already does). Records still tied keep the batch's
order (stable sort). The record tuple keeps its shape, so the event-building code below
the sort is unchanged.

## Trade-offs and assumptions

- "Ends before starts" assumes back-to-back steps are sequential (the usual agent loop:
  model, then tool, then model). Two unrelated spans where one starts as the other ends
  can't be told apart from that, and either order is consistent with the timestamps.
- A zero-duration model call followed by a tool on the same timestamp still sorts the
  tool's start first (rule 3); zero-duration model calls are rare.
- Siblings ending on the same timestamp still keep the batch's order; nothing in the
  span says which came first.
- Only the OTLP/OpenInference import path changes. Live sessions, `advisor/otel.py`
  (its own OTLP reader) and the coding-agent importers are untouched.

## Tests

`tests/test_otlp_tie_order.py` (no FastAPI): back-to-back and nested order, order
independent of batch order, Advisor turn attribution, overview first error,
zero-duration spans, parent ending as a child starts, distinct timestamps unchanged.
