# Export sessions as OTLP/JSON GenAI traces

## Problem

Agent Tracer can import OTLP GenAI spans (#15) but cannot hand a run to anything else.
A developer who debugged a run on a laptop cannot share it in the team's Phoenix, Langfuse,
Jaeger or Tempo, and the roadmap's "one trace format" depends on traces flowing both ways.

## Goal and competitive gap

- Langfuse, Arize Phoenix and LangSmith all accept OTLP and position OpenTelemetry as the
  interchange format: <https://langfuse.com/docs/opentelemetry/get-started>.
  Phoenix exports traces only through its own CLI and API:
  <https://arize.com/docs/phoenix/tracing/how-to-tracing/importing-and-exporting-traces/retrieve-traces-via-cli>.
- The OpenTelemetry GenAI conventions define the span names and attributes:
  <https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/>.
- Phoenix can export traces to files, but none of the hosted tools let you start local and
  push one chosen run to another backend. Agent Tracer becomes the local-first front end that
  does not lock traces in.

## Goals

- Session → one OTLP trace with GenAI spans (`invoke_agent`, `chat`, `execute_tool`), nesting,
  usage, cost, errors and step IDs.
- Metadata-only by default; content behind an explicit flag, truncated.
- File, API download and a POST to an OTLP/HTTP JSON receiver.
- Round-trips through Agent Tracer's own importers.

## Non-goals

- OTLP/protobuf or gRPC (JSON is accepted by every collector and backend listed above).
- Live streaming export while a run is in progress.
- Exporting context snapshots as structured messages.

## Design

`backend/otlp_export.py` pairs `llm.*`/`tool.*` start and completion events (by call ID, then
name order), derives a trace ID from the session ID and span IDs from call IDs with SHA-256,
and maps `parent_call_id` to `parentSpanId`. Remaining events become span events on the
narrowest span open at their timestamp. `post()` uses `urllib` with the user's endpoint and
headers. `GET /api/sessions/{id}/otlp` returns the document as an attachment.

```mermaid
flowchart LR
    s[(Session events)] --> p[pair calls]
    p --> m[GenAI attributes]
    m --> d[OTLP/JSON document]
    d --> f[file / API download]
    d --> h[POST /v1/traces]
    h --> c[Collector, Phoenix, Langfuse, Jaeger, Tempo]
    d -. round trip .-> i[POST /api/external/otlp]
```

## Alternatives

- Depend on `opentelemetry-sdk` and replay spans through an exporter: heavier dependency and
  harder to keep IDs deterministic; plain JSON needs nothing.
- Export content by default: simpler, but a shared backend is the wrong default place for
  prompts and tool output.

## Testing

`tests/test_otlp_export.py`: span names, kinds, parents, status, usage and cost attributes,
open calls, span events, deterministic IDs; content excluded by default and truncated when
included; round trip through `backend.otlp.parse_otlp` and the advisor's OTLP reader; orphan
completions and empty sessions; the API download; the CLI file output, `--all`, unknown
sessions; and a POST to an in-process HTTP receiver on 127.0.0.1, plus a refused endpoint.

## Risks

- The GenAI conventions are still in Development status upstream; attribute names may change.
  The mapping lives in one function and the round-trip tests catch drift on our side.
- `--include-content` can leak secrets to a shared backend; the flag is explicit and the docs
  say to check content first. Capture-time redaction (#25) reduces the risk.
