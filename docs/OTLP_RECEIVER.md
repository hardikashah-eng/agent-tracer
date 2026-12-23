# Receive traces over OTLP/HTTP

Agent Tracer answers on the standard OpenTelemetry trace path, `POST /v1/traces`, so any
OpenTelemetry SDK, instrumentor or Collector can send to it without a custom exporter.
It reads both OTLP/HTTP encodings, `http/json` and `http/protobuf`, with or without gzip.

```bash
export AGENT_TRACER_INGEST_TOKEN=$(python -c 'import secrets; print(secrets.token_urlsafe(24))')
agent-tracer open                      # or: python -m uvicorn backend.main:app --port 8000

# in the shell that runs your agent
export OTEL_TRACES_EXPORTER=otlp
export OTEL_EXPORTER_OTLP_ENDPOINT=http://127.0.0.1:8000
export OTEL_EXPORTER_OTLP_PROTOCOL=http/protobuf       # or http/json
export OTEL_EXPORTER_OTLP_HEADERS="x-tracer-token=$AGENT_TRACER_INGEST_TOKEN"
```

SDKs add `/v1/traces` to `OTEL_EXPORTER_OTLP_ENDPOINT` themselves. To send from an
OpenTelemetry Collector instead, add an `otlphttp` exporter with
`endpoint: http://127.0.0.1:8000` and the same header, or an `Authorization: Bearer <token>`
header; both are accepted.

## What is kept

The receiver uses the same metadata-only importer as `POST /api/external/otlp`
([design](design/2026-12-12-openinference-import.md)):

| Span convention | Becomes |
|---|---|
| OpenTelemetry GenAI (`gen_ai.operation.name`) | `llm.*`, `tool.*` and `agent.*` calls |
| OpenInference (`openinference.span.kind`, Arize Phoenix instrumentors) | the same, retriever and guardrail spans as tools |
| anything else (HTTP, database, framework spans) | collapsed; its children hang under the nearest kept span |

Names, IDs, timings, status and token counts are stored. Prompts, responses, tool
arguments, span names and span events are not; with `http/protobuf` they are skipped
while decoding. The resource's `service.name` is kept as the session's `service_name`.
Stored events pass through the same secret redaction as every other import.

## One session per trace

SDKs send a trace in several batches: children usually arrive before their parent
ends. Each batch is merged into the session for its trace ID, so a run shows up as
one session that fills in as spans arrive. A batch sent twice (an exporter retry)
adds nothing. A span first sent without an end time is replaced when its end arrives.

## Replies

| Case | Status | Body |
|---|---|---|
| stored | 200 | empty `ExportTraceServiceResponse` (`{}` in JSON) |
| a trace has no GenAI or OpenInference span | 200 | `partialSuccess.rejectedSpans` counts its spans |
| missing or wrong token | 401 | JSON error |
| malformed batch | 400 | `google.rpc.Status`, code 3; the batch is never echoed |
| over 2 MiB, before or after gzip | 413 | `google.rpc.Status`, code 8 |
| other content type or encoding | 415 | `google.rpc.Status`, code 12 |

Error bodies use the request's encoding: protobuf for `application/x-protobuf`,
JSON otherwise. OTLP exporters do not retry 400, 401, 413 or 415.

## Limits

- No gRPC (port 4317) and no OTLP logs or metrics; only traces over HTTP.
- At most 4,096 spans and 2 MiB per batch, as for `POST /api/external/otlp`. SDK
  batch processors send 512 spans per batch by default.
- If a structural span (a chain or HTTP span) and its children arrive in different
  batches, the children keep the structural span's ID as their parent.
- Coding agents such as Claude Code have their own OpenTelemetry settings; their
  spans are kept only if they carry one of the two conventions above. Anything else
  is counted in `rejectedSpans`, so the exporter logs what was not stored.
