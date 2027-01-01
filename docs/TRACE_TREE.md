# One trace tree across agents

When one agent hands work to another (an A2A `message/send`, a sub-agent tool, an HTTP call to
an agent in another framework), each agent records its own session. The trace tree stitches
those sessions back together: the called session hangs under the call that made the handoff, so
a run that crossed agents and frameworks reads as one tree.

It uses the [W3C Trace Context](https://www.w3.org/TR/trace-context/) `traceparent` header, the
same header OpenTelemetry, A2A over HTTP and most HTTP clients already pass along.

```text
trace 0f1e2d3c4b5a69788796a5b4c3d2e1f0: 3 session(s), 2 handoff(s), 6 call(s); frameworks: crewai, langgraph
+- agent orchestrator [langgraph] session 0f1e2d3c4b5a (completed)
  +- llm gpt-4o ok 1.20s
  +- tool a2a.send_message ok 8.40s
    +- agent researcher [crewai] session 1a2b3c4d5e6f (completed)
      +- tool web_search ok 1.30s
      +- tool delegate_to_coder ok 6.40s
        +- agent coder [crewai] session 2b3c4d5e6f70 (failed)
          +- llm claude-sonnet ok 2.60s
            +- tool run_tests error 2.90s
```

Try it on the bundled example: `python -m backend.trace_tree examples/trace_tree/three_agents.json`.

## Wire it up

Two lines per handoff, one on each side.

**The caller** sends a `traceparent` header on the handoff, made from its session and the call
it is inside:

```python
from backend.trace_tree import traceparent_for

client.emit('tool.before', 'a2a.send_message', {'agent': 'researcher'}, call_id='send-1')
headers = {'traceparent': traceparent_for(client.session_id, 'send-1', my_metadata)}
# ... POST the A2A request with these headers ...
```

Pass the metadata your own session was created with: if your agent was itself called with a
`traceparent`, the header keeps your caller's trace ID.

**The called agent** records the header it received as session metadata:

```python
from backend.trace_tree import child_metadata

metadata = child_metadata(request.headers.get('traceparent'), {'agent': 'researcher', 'framework': 'crewai'})
client.connect(metadata)            # external agents (TelemetryClient)
# or: tracer.create(metadata)       # in-process agents
```

`child_metadata` drops a missing or malformed header, as the spec requires, so the session then
starts its own trace. Any session metadata with a valid `traceparent` key works the same way;
the helpers only save you from building the string yourself.

Agents traced with OpenTelemetry and imported over OTLP need no change: their call IDs already
are span IDs, so a called agent that received the header from an OTel-instrumented caller is
matched to that caller's span.

## Read it

| Where | What |
|---|---|
| `python -m backend.trace_tree [FILES] [--db PATH]` | Every trace that crossed agents, as text; `--trace ID`, `--session ID`, `--all` (single-session traces too), `--json` |
| `GET /api/traces` | Traces that crossed agents (`?all=true` for every trace): sessions, agents, frameworks, handoff and call counts, warnings |
| `GET /api/traces/{trace_id}` | One trace with its nested tree |
| `GET /api/sessions/{id}/trace` | The trace that holds a session |

The CLI reads session JSON files (`{id, events, metadata}` objects or lists of them) and/or the
SQLite database (`$AGENT_TRACER_DB` by default). It only reads.

Each trace lists every `handoffs` entry (calling session and call, called session and agent,
the span ID, and whether it matched by trace ID or by span ID alone) and `warnings`:

- *parent span … is not in any recorded session*: the caller was not recorded here, for example
  a gateway traced in another system. The session is shown as a root of the trace.
- *… is recorded in more than one session*: two sessions hold a call with that span ID; nothing
  is guessed.
- *… would close a cycle*: two sessions name each other as caller; one link is left out.

## How it decides

- **Trace ID.** A session with a valid `traceparent` uses its trace ID. Any other session uses
  its own ID when that already is 32 lower-case hex characters (agent-tracer's own session IDs
  are), or a SHA-256 of it.
- **Span ID of a call.** The call ID itself when it is 16 lower-case hex characters (OTLP
  imports), else the first 16 hex characters of SHA-256 over `span:{session_id}/{call_id}`.
  Callers can compute it without asking the server.
- **Match.** The called session's parent-id is looked up among every recorded call. A call in a
  session with the same trace ID wins; a call in a session whose trace ID was derived (no
  header) also matches by span ID alone, which is how OTLP imports, whose trace ID is not kept,
  are joined. Sessions with the same trace ID and no link between them become sibling roots.
- The tree is computed when asked, from what is stored; nothing new is written.

## Limits

- Only the `traceparent` header is read; `tracestate` and baggage are ignored.
- Upper-case headers are refused, as the spec's lower-case grammar says.
- A session imported over OTLP keeps its span IDs but not its trace ID, so it can be a caller
  (matched by span ID) but not a called agent. A future change to the OTLP importer can keep
  the trace ID.
- There is no UI view yet; the API returns the tree for one.
