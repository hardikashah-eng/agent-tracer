# OTLP export: one span ID per call, not per call ID

**Status:** implemented (branch `claude/2026-12-21-otlp-unique-span-ids`)

## Problem

`backend/otlp_export.py` built span IDs in a dict keyed by call ID. When two calls in one session
carried the same call ID, the second entry overwrote the first and both spans were written with
the same `spanId`. That happens with ordinary input:

- the tracer accepts a call ID again once the earlier call with it has ended
  (`Tracer.emit` only tracks *open* calls), and the exporter's own `_pair` pops a call ID when its
  call completes, so it expects reuse;
- calls are keyed by `(family, call_id)`, so an llm call and a tool call may share an ID.

The OpenTelemetry trace data model identifies a span by its trace ID and span ID, so a span ID
must be unique within a trace (OTLP `trace.proto`, `Span.span_id`; OpenTelemetry specification,
"SpanContext"). Agent Tracer's own importer (`backend/otlp.py`) rejects such a document with
`Duplicate span ID`, so the export did not load back through `POST /api/external/otlp`, which the
module docstring promises. Other backends merge or drop one of the spans.

A second, related case: a call whose `parent_call_id` equals its own call ID got
`parentSpanId == spanId`, which the importer rejects as a cyclic parent link.

## Change

- Each call gets its own span ID, seeded as before (`span:{session}:{family}:{call_id}:{index}`), so
  sessions with unique call IDs export byte-for-byte the same IDs. A salt is added only in the
  unlikely case of a 64-bit prefix collision with an ID already used.
- A `parent_call_id` resolves to the latest *earlier* call with that ID, never the call itself;
  with no earlier one, the first later one; otherwise the root `invoke_agent` span.

## Trade-offs and assumptions

- "Latest earlier call" is a heuristic for a reused parent ID. It matches how the tracer reuses
  IDs (only after the earlier call ended), but a parent that is not the most recent holder of
  the ID would be misattributed. Events carry no other link to disambiguate.
- A self-named parent now attaches to the root (or to another call with that ID) rather than
  producing an invalid self-loop.
- No change to the importer: rejecting duplicate span IDs there is correct.
