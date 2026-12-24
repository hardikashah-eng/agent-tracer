# Auto-instrument the OpenAI and Anthropic SDKs

Date: 2026-12-12 · Status: proposed · Roadmap: Month 1, "auto-instrument the OpenAI and Anthropic SDKs, LangGraph, CrewAI and Google ADK"

## Problem

To see a run in agent-tracer today, a developer adds `tracer.emit(...)` or
`TelemetryClient.emit(...)` around every model call. Most agents call the OpenAI or Anthropic
SDK directly or through a framework, so the same boilerplate is written again in every
project, and token usage is often left out, which empties the token and cost views.

## Goal and competitive gap

Goal: the best tracing tool for developers, with "five frameworks traced with no code change"
as a roadmap success measure.

- Langfuse ships a drop-in OpenAI wrapper (`from langfuse.openai import openai`) and an
  Anthropic integration (https://langfuse.com/docs/integrations/openai/python/get-started).
- Arize Phoenix ships `openinference-instrumentation-openai` / `-anthropic`, which patch the
  SDK classes (https://github.com/Arize-ai/openinference).
- agent-tracer has neither. With this PR, `python -m backend.instrument agent.py` gives the
  same zero-change start, into the live debugger the others lack.

## Goals

- Zero-change runner, process-wide `autoinstrument()`, and per-client `instrument()`.
- OpenAI chat completions and Responses API, Anthropic messages; sync, async and streaming.
- Usage in the aliases the flame chart (`cached_tokens`, `reasoning_tokens`) and Harness
  Advisor (`cache_read_input_tokens`) read, with cached tokens as a subset of input.
- Private by default: no prompt or completion content unless `capture_content=True`.
- No new dependencies: the SDKs are never imported unless installed and patched.

## Non-goals

- LiteLLM (used by CrewAI) and `google-genai` (used by Google ADK): they do not go through
  these SDK classes; each needs its own small hook (follow-ups).
- Pausing at a model call from another process (Month 2 control channel).
- Tool-call spans: tool execution happens in user code; the model's requested tool names are
  recorded on `llm.after`.

## Design

```mermaid
flowchart LR
    run["python -m backend.instrument agent.py"] --> auto["autoinstrument()<br/>patch SDK classes"]
    code["autoinstrument() / instrument(client)"] --> wrap
    auto --> wrap["_wrap(create)<br/>sync or async"]
    wrap -- "llm.before" --> rec["_Recorder"]
    wrap -- "result / stream proxy / exception" --> rec
    rec --> sink{"sink"}
    sink -- "same process" --> tracer["Tracer.emit(session)"]
    sink -- "other process" --> tel["TelemetryClient.emit<br/>POST /api/external/..."]
    rec -. "extract.py: request fields,<br/>usage, tool calls, errors" .-> rec
```

- `backend/instrument/extract.py`: provider tables (client attribute paths and class paths),
  request summary, response extraction for each operation, usage normalization, error
  classification (HTTP 408, 409, 429 and 5xx, as the SDKs retry them unless their `x-should-retry`
  header says otherwise; timeouts and connection errors are retryable) and
  `StreamState` for chat chunks, Responses `response.completed` events and Anthropic stream events.
  It reads attributes or dict keys, so it needs no SDK import.
- `backend/instrument/__init__.py`: `_wrap` replaces `create` with a wrapper that keeps the
  signature behaviour (all arguments pass through, the SDK result or stream is returned),
  marks the original for idempotency and undo, and turns `stream=True` results into a proxy that
  records one `llm.after` on exhaustion, `close()` or context exit. Sinks: `TracerSink`
  (in-process session) and `TelemetrySink` (external API). Every sink error is caught.
- `backend/instrument/__main__.py`: connects a `TelemetryClient`, emits `agent.start`, patches,
  runs the script or module with its own `sys.argv`, and emits `agent.completed` or
  `agent.failed` (exit codes are kept).

## Alternatives considered

- OpenTelemetry instrumentation plus the OTLP importer: needs the OTel SDK and an exporter
  configured, and arrives after the run instead of live; it stays supported for teams that
  already have it.
- Proxying HTTP (a local OpenAI-compatible gateway): catches every client but needs base-URL
  changes and sees no SDK-level stream structure.
- `wrapt`: a new dependency for something a 10-line wrapper does.

## Testing

`tests/test_instrument.py` (23 tests) with fake SDK objects: chat and Responses usage and tool
calls, Anthropic cache accounting, content off by default and opt-in, error recording with
retryability, streaming (exhausted, closed early, Anthropic events, async), recording failure
never breaking the call, telemetry sink, idempotent instrument and undo, advisor compatibility,
class patching and undo, and the runner (script success, exceptions, exit codes, missing token,
unreachable server). `tests/test_instrument_real_sdks.py` runs against the real `openai` 3.68 and
`anthropic` 2.20 packages on an in-process mock HTTP transport (no network or keys); it is
skipped when the SDKs are not installed, as in CI. Full suite 146 passed on 3.13 and 3.10.

## Risks and follow-ups

- SDK internals move (e.g. module paths); patching is by class found through the public
  re-export path and failures to find a class are skipped, not fatal. The real-SDK test catches
  drift when run with the SDKs installed.
- The external API posts each event synchronously (5 s timeout); batch or background sending is
  a follow-up for latency-sensitive agents.
- Follow-ups: LiteLLM and google-genai hooks (CrewAI, ADK), `context.snapshot` emission with
  `capture_content`, Anthropic `messages.stream()` helper.
