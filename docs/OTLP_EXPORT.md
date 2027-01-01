# Export traces as OpenTelemetry (OTLP/JSON)

Debug on your laptop, then hand the same run to any OpenTelemetry backend:
Jaeger, Grafana Tempo, Arize Phoenix, Langfuse, Datadog or an OpenTelemetry
Collector. Each session becomes one trace that follows the
[GenAI semantic conventions](https://opentelemetry.io/docs/specs/semconv/gen-ai/).

```bash
python -m backend.otlp_export --db data/agent-tracer.sqlite3 --session <id> -o run.otlp.json
python -m backend.otlp_export --db data/agent-tracer.sqlite3 --all -o all.otlp.json
# straight to a local collector or Phoenix (OTLP/HTTP JSON receiver)
python -m backend.otlp_export --db data/agent-tracer.sqlite3 --session <id> \
    --endpoint http://localhost:4318/v1/traces
```

API: `GET /api/sessions/{id}/otlp` downloads the file. The same file loads back
into Agent Tracer with `POST /api/external/otlp`.

## Mapping

| Agent Tracer | OTLP span | Main attributes |
|---|---|---|
| session | `invoke_agent {agent}` (root) | `gen_ai.conversation.id`, `agent_tracer.status`; error status for failed runs |
| `llm.before` … `llm.after` | `chat {model}` (CLIENT) | `gen_ai.request.model`, `gen_ai.response.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`, `gen_ai.usage.cache_creation.input_tokens`, `gen_ai.usage.reasoning.output_tokens`, `agent_tracer.cost_usd` |
| `tool.before` … `tool.after` | `execute_tool {tool}` | `gen_ai.tool.name`, `gen_ai.tool.call.id`, `error.type` |
| `parent_call_id` | `parentSpanId` | calls without a parent hang under the root |
| other events | span events | kind, name and `agent_tracer.seq` only |

Trace and span IDs are derived from the session and call IDs, so exporting the
same session twice gives the same IDs. A call with no completion has no end time
and `agent_tracer.incomplete=true`.

## Content

By default **no prompt, response, tool argument, tool result or free-text call error is exported**.
The export retains names, timings, token counts, costs, error status codes and error types.
`--include-content` (API: `include_content=true`) adds the opt-in GenAI
attributes `gen_ai.input.messages`, `gen_ai.output.messages`,
`gen_ai.tool.call.arguments` and `gen_ai.tool.call.result`, plus free-text call error
messages. Each is cut to
`--max-content-chars` (default 4000). Check the content before sending it to a
shared backend.
