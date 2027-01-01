# Trace OpenAI and Anthropic SDK calls without code changes

```bash
export AGENT_TRACER_INGEST_TOKEN='a-long-random-local-token'
uvicorn backend.main:app --port 8000          # or: agent-tracer serve
python -m backend.instrument my_agent.py --its-own-args
python -m backend.instrument -m my_package.agent --its-own-args
```

The runner patches the installed SDK classes (`openai` chat completions and responses,
`anthropic` messages, sync and async), runs your script unchanged and sends one session per run
to the server through the token-protected external API (`AGENT_TRACER_URL`, default
`http://127.0.0.1:8000`). Frameworks that call these SDKs underneath, such as LangChain and
LangGraph chat models or the OpenAI Agents SDK, are traced the same way.

In code, either patch every client in the process or wrap one client:

```python
from backend.instrument import autoinstrument, instrument
from backend.tracer import tracer

session = tracer.create({'agent': 'demo'})
autoinstrument(session=session)                 # all clients in this process
client = instrument(OpenAI(), session=session)  # or just this one
```

Each call records `llm.before` (model, message count, tool names offered, limits) and
`llm.after` (response model, finish reason, tools the model called, token usage with cached
and reasoning counts) or `llm.error` (type, HTTP status, whether it is retryable). Streams are
recorded once, when exhausted or closed (`stream_complete` says which). An exception your
own code raises inside `with stream:` closes the stream early (`stream_complete: false`);
only the provider's own errors become `llm.error`.

- Prompts and completions are **not** recorded unless you pass `capture_content=True`
  (`--capture-content` for the runner); API keys are never read.
- Recording failures are logged once and never break the SDK call.
- `instrument()` works on SDK objects or anything with the same shape; `uninstrument()` and
  `unpatch_all()` undo it.

Design: [docs/design/2026-12-12-sdk-autoinstrument.md](design/2026-12-12-sdk-autoinstrument.md).
