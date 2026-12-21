# Standard OTLP/HTTP trace receiver

Date: 2026-12-21 · Status: proposed · Backlog: TRC-05 (P0, Jan "Adoptable 2.0 beta"):
"OTLP ingest endpoint for OpenTelemetry GenAI spans"

## Problem

Agent Tracer already imports OTLP/JSON on its own path, `POST /api/external/otlp`
(PR #15, OpenInference added in the Dec 12 import work). That path is not one an
OpenTelemetry exporter can use as is:

- Exporters post to `<endpoint>/v1/traces`. Pointing `OTEL_EXPORTER_OTLP_ENDPOINT` at
  Agent Tracer gives 404 today, so a developer needs a Collector or a custom exporter.
- Most SDKs default to `http/protobuf`, which the current path refuses (415).
- A batch with no GenAI span is refused with 422. A live exporter sends many such
  batches (HTTP, database spans) and logs an error for each.
- Each call opens a new session per trace. SDK batch processors flush every few
  seconds, so one agent run would be split over many sessions.

## Item and goal

TRC-05 is the first P0 agent-tracer item that is not on `main`, not in an open pull
request and does not depend on unmerged work (TRC-01, -02, -08, -14, -15, -17, -25, -26
have open PRs; TRC-03, -07, -11, -16, -27 depend on them). The repo goal is the best
tracing and analysis tool for developers, on a laptop or in the cloud: being a drop-in
OTLP endpoint means any instrumented agent shows up with no new SDK.

## Goals

- `POST /v1/traces` per the OTLP/HTTP spec: `application/json` and
  `application/x-protobuf`, gzip, spec status codes, `ExportTraceServiceResponse` with
  partial success, `google.rpc.Status` error bodies in the request's encoding.
- No new runtime dependency: protobuf is decoded with the standard library.
- One session per trace ID across batches; exporter retries add nothing.
- Same privacy as today: metadata only, secrets redacted, batch never echoed.
- Contract tests with OTel GenAI and OpenInference fixtures in both encodings.

## Non-goals

- OTLP/gRPC on port 4317 (needs grpcio, a new dependency).
- OTLP logs and metrics.
- Live push of merged events to open WebSocket viewers (the UI reads them on open).
- Changing `POST /api/external/otlp`; it keeps its behaviour and its 422 on an empty batch.

## Design

```mermaid
flowchart LR
    exp["OTel SDK or Collector"] -- "POST /v1/traces" --> auth["token: X-Tracer-Token or Bearer"]
    auth --> ct{"Content-Type"}
    ct -- json --> gz["gunzip, capped at 2 MiB"]
    ct -- protobuf --> gz
    gz --> dec["json.loads / otlp_proto.decode_trace_request"]
    dec --> parse["otlp.parse_otlp_traces: (traces, skipped)"]
    parse --> merge["Tracer.import_traces: merge by trace ID"]
    merge --> resp["ExportTraceServiceResponse (+ partialSuccess)"]
```

- `backend/otlp_proto.py`: a wire-format reader for the trace request messages
  (field numbers from opentelemetry-proto). It builds the OTLP/JSON dict shape so the
  existing importer is reused unchanged. It keeps IDs (bytes to hex), timestamps
  (fixed64 to decimal strings), status code and scalar attributes; it skips span
  names, events, links, arrays, maps and bytes values. Unknown fields are skipped;
  groups, truncated fields and wrong wire types for known fields raise `ValueError`.
  A budget of 262,144 spans plus attributes (and 4,096 spans) bounds memory.
  It also encodes the two reply messages.
- `backend/otlp.py`: `parse_otlp_traces` returns each trace's ID, `service.name` and
  events, plus the count of spans in traces with nothing to import. `parse_otlp` wraps it
  and keeps its old contract.
- `backend/otlp_receiver.py`: content-type and bearer parsing, bounded gzip,
  `merge_events`, reply bodies. Framework-free, so it is tested without FastAPI.
- `Tracer.import_traces`: finds the session whose metadata has `source: otlp-http` and the
  trace ID, merges, renumbers, recomputes status, saves once per batch.
- `backend/main.py`: the route, next to the ingest-token check.

Merge rule: events are keyed by (span ID, start or end). The first copy wins, except a
real end replaces an `.incomplete` end. Events are re-sorted by time, starts before ends
at equal times, and renumbered from 1.

## Alternatives considered

- **Depend on `opentelemetry-proto` and `protobuf`.** Correct by construction, but adds
  two runtime dependencies to a tool that installs with three. The tests use the
  protobuf runtime, when installed, as an independent encoder to check the hand decoder.
- **Ask users to run a Collector that converts to JSON.** Extra moving part on a laptop;
  still leaves the batch-splitting problem.
- **Buffer spans until the root span ends.** Needs timers and loses data on restart;
  merging on arrival shows progress and survives restarts.
- **Make `/api/external/otlp` lenient.** Would change an existing contract (422 on empty
  batches, one session per call) that scripts may rely on.

## Testing

- `tests/test_otlp_http.py` (42 tests, no FastAPI needed): a hand-assembled golden
  protobuf request; protobuf and JSON give identical timelines for GenAI and
  OpenInference fixtures; content skipped while decoding; int64 sign handling;
  malformed and oversized inputs; gzip bounds; partial-success counts; merging split
  batches, retries and late ends; persistence across a restart; redaction of
  `service.name`; an Agent Tracer export loads back through the receiver.
- `tests/test_otlp_http_api.py` (6 tests, needs FastAPI): tokens in both headers,
  JSON and gzip protobuf posts, one session per trace over two posts, partial success,
  400, 413 and 415 replies with no echo.
- Tests that encode with the protobuf runtime skip when it is not installed.

## Risks

- A hand decoder can drift from the spec. Mitigation: field numbers are stable in
  OTLP 1.x; the cross-check tests use Google's encoder with the same layout.
- Finding the session for a trace scans sessions under the tracer lock: fine for a
  laptop's thousands of sessions, slow for a team server with very many.
- Re-sorting renumbers `seq`, so a viewer that cached a session must reload it.

## Trade-offs and assumptions

- 401 replies stay JSON (the token check runs before the content type is read).
- Traces with no GenAI or OpenInference span are reported as rejected spans, so
  exporters log them; spans collapsed inside a kept trace are not counted.
- Assumed: OTLP exporters set `Content-Type` exactly as the spec says; a missing or other
  type gets 415.
- The ingest token is still required on a laptop: safer default, one environment variable.

## Follow-ups

- Index sessions by trace ID (or a store column) for team mode with Postgres (TRC-08).
- Push merged events to live viewers.
- Re-link children whose structural parent arrived in an earlier batch.
- Install `protobuf` in CI so the cross-check tests run there, not only locally.
- OTLP/gRPC behind an optional extra.
- Check Claude Code's trace beta end to end (TRC-05 validation); map its span attributes
  if they use neither convention.
