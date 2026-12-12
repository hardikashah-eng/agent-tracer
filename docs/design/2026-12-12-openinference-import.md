# OpenInference span import

Date: 2026-12-12 · Status: proposed · Roadmap: Month 1, "Merge OTLP GenAI import (#15) and add OpenInference"

## Problem

PR #15 made `POST /api/external/otlp` import OpenTelemetry GenAI spans. A large share of
agent traces in the wild use the other open convention, OpenInference: every
`openinference-instrumentation-*` package (OpenAI, Anthropic, LangChain and LangGraph,
LlamaIndex, CrewAI, DSPy, Bedrock, Google ADK and more) and Arize Phoenix emit
`openinference.span.kind` and `llm.*` / `tool.*` attributes, not `gen_ai.operation.name`.
Today those spans are rejected with "No supported GenAI spans". The importer also drops
token counts, so the flame chart's token and cost views stay empty for imported runs.

## Goal and competitive gap

Goal: the best tracing and analysis tool for developers, laptop or cloud, that works across
frameworks. Arize Phoenix's whole instrumentation ecosystem speaks OpenInference
(semantic conventions: https://www.mintlify.com/Arize-ai/openinference/spec/semantic-conventions;
Phoenix: https://github.com/arize-ai/phoenix). Langfuse also ingests OpenInference spans
over OTLP. Accepting the same spans lets a developer point an existing instrumentor at
agent-tracer and get its live-debugging views, with no new SDK.

## Goals

- Map every OpenInference span kind; keep the importer metadata-only (no `input.value`,
  `output.value`, message attributes or `span.name`, which can hold user text).
- Read token counts from both conventions into the `usage` shape the UI already reads.
- Teach the Harness Advisor's OTel reader the same keys, where content is allowed because
  it reads a local export file the user chose.

## Non-goals

- OTLP/protobuf or a live gRPC/HTTP OTLP receiver (follow-up).
- Grouping several traces into one session by `session.id` in the inspection importer
  (the advisor already groups; the inspection importer keeps one session per trace).

## Design

```mermaid
flowchart LR
    span["OTLP/JSON span"] --> cls{"_classify(attrs)"}
    cls -- "gen_ai.operation.name" --> g["GEN_AI_KINDS"]
    cls -- "openinference.span.kind" --> o["OPENINFERENCE_KINDS"]
    g --> k["llm / tool / agent / None"]
    o --> k
    k -- "None (CHAIN, PROMPT, unknown)" --> collapse["children re-parented<br/>to nearest captured ancestor"]
    k --> ev["before / after events<br/>usage on the end event"]
```

| OpenInference kind | agent-tracer | Name from |
| --- | --- | --- |
| LLM, EMBEDDING | `llm.*` | `llm.model_name` |
| TOOL | `tool.*` | `tool.name` |
| RETRIEVER, RERANKER, GUARDRAIL, EVALUATOR | `tool.*` with `span_kind` | the kind (lower case) |
| AGENT | `agent.*` | `agent.name` |
| CHAIN, PROMPT, UNKNOWN | structural, collapsed | n/a |

Usage keys (first present wins): `input_tokens` from `gen_ai.usage.input_tokens` or
`llm.token_count.prompt`; `output_tokens` from `gen_ai.usage.output_tokens` or
`llm.token_count.completion`; `total_tokens`; `cached_tokens` from
`gen_ai.usage.cache_read.input_tokens` or `llm.token_count.prompt_details.cache_read`;
`cache_creation_input_tokens`; `reasoning_tokens` from
`llm.token_count.completion_details.reasoning`. Counts must be non-negative integers below
10^12 (`intValue` as int or decimal string, or a whole `doubleValue`); anything else is dropped.
When a span carries both conventions, GenAI wins. Usage goes only on the end event, so the
before and after events no longer share one payload object.

## Alternatives considered

- A separate `/api/external/openinference` endpoint: both conventions arrive in the same OTLP
  batches (mixed instrumentors are common), so one parser is simpler for users.
- Translating OpenInference to GenAI attributes first: loses kinds GenAI has no name for
  (retriever, reranker, guardrail, evaluator).

## Testing

`tests/test_openinference.py` (17 tests): a LangGraph-shaped AGENT, CHAIN, LLM, TOOL,
RETRIEVER tree (chain collapse, parent links, error status), usage only on the end event,
no content or span names imported, GenAI usage and response-model fallback, invalid counts,
lower-case kinds, unknown kinds, both conventions on one span, the API endpoint, and the
advisor reader (usage, tool arguments and result, `session.id` grouping). Existing OTLP
tests unchanged. Full suite 140 passed on Python 3.13 and 3.10.

## Risks and follow-ups

- OpenInference is still evolving; unknown kinds are ignored rather than rejected.
- Follow-ups: OTLP/protobuf and a live OTLP receiver, optional `session.id` grouping in the
  inspection importer, and an end-to-end sample captured from a real instrumentor.
