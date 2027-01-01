# Record and replay model and tool calls

Record a run once, with the real model and the real tools. Replay it as often as you like:
every model answer and tool result comes from the recording, so the replay is offline, costs
nothing, and takes the same path every time. When you change the agent, the replay report says
where it now asks something different from the recording.

```bash
agent-tracer record --run-id bad-run-42 -- python my_agent.py --task "fix the flaky test"
agent-tracer replay bad-run-42 -- python my_agent.py --task "fix the flaky test"
agent-tracer replay bad-run-42 --fail-on-divergence --report report.json -- python my_agent.py ...
agent-tracer cassette show bad-run-42
```

The recording (a *cassette*) is saved to `~/.agent-tracer/cassettes/bad-run-42.json`
(`AGENT_TRACER_CASSETTES`, `AGENT_TRACER_HOME` or `--dir` to change). Without `--run-id` the
name is the date, time and a random suffix, printed when the run ends. `python -m
backend.cassette record|replay|cassette ...` does the same without the installed command.

## What is recorded

| Call | How it is hooked | What the cassette keeps |
| --- | --- | --- |
| OpenAI chat completions and Responses, Anthropic messages (sync, async, streaming) | the SDK classes are patched for the run, the same classes [auto-instrumentation](AUTO_INSTRUMENT.md) patches; frameworks that call these SDKs underneath, such as LangChain and LangGraph chat models, go through the same hook, including requests for the raw HTTP response (checked with fakes, not yet against the real frameworks) | request fingerprint, the normalized request, the response (or every stream chunk, or the error) |
| Your tools | `@tool` from `backend.cassette`, `call_tool(name, fn, args)`, or `TelemetryClient.tool(...)` | tool name and arguments, the result or the error |

```python
from backend.cassette import record, replay, tool, span, wrap_client

@tool
def search(query: str) -> dict: ...

with record('bad-run-42'):                 # real calls; saved when the block ends, even on failure
    run_agent()

with replay('bad-run-42') as run:          # nothing live; non-loopback network is refused
    run_agent()
report = run.report()                      # divergences, tool sequence, match counts
```

Outside `record()` and `replay()`, `@tool` functions and patched SDK methods behave exactly as
before. `wrap_client(client)` hooks one client object instead of the SDK classes (useful in
tests with fake clients); pass `sdks=False` to `record()`/`replay()` to leave the classes alone.
`with span('planner'):` names a part of your agent so positions are counted within it.

Pass `session=` (and `tracer=`) or `telemetry=` to `record()`/`replay()` to see the run in the
debugger as well: calls become the usual `llm.*` and `tool.*` events with a `cassette` field,
each cassette entry keeps the `call_id` of its events, and the cassette's run ID defaults to the
session ID. On the command line, `--trace` sends the run to the server named by
`AGENT_TRACER_URL` with `AGENT_TRACER_INGEST_TOKEN`. A replay ends with a `cassette.report` event.

## How a replayed call is matched

1. **Exact fingerprint.** A SHA-256 over the canonical request: provider, operation, model,
   messages (or `input`), `system`, `instructions`, tools and every other parameter except
   transport settings (`timeout`, `extra_headers`, `user`, `metadata` and similar). Keys are
   sorted, `None` values dropped, line endings normalized, and a single text block equals the
   plain string. For a tool: its name and arguments.
2. **Position within the span path.** If no recorded call has that fingerprint, the call at the
   same position under the same span path (for example the third `model:gpt-4o` call inside
   `tool:research`) is served, and the difference is reported.
3. **Miss**, handled by `--miss` / `miss=`:

| Policy | On a call the cassette does not hold |
| --- | --- |
| `fail` (default) | raise `ReplayMiss`; nothing live is ever called |
| `passthrough` | call the real model or tool and count it in `external_calls` (network is allowed) |
| `stub` | return an empty, well-formed answer (`stub=` to supply your own) |

A tool that is replayed is not run, so calls the original tool made inside it (a sub-agent's
model calls, for example) count as covered, not missing.

Recorded failures are raised again: built-in exceptions (`TimeoutError`, `ValueError`, ...) with
their own type, others as `ReplayedError` with `error_type` and `status_code` (for example 429).

## The report

```json
{"run_id": "bad-run-42", "requests": 7, "matched": {"exact": 6, "position": 1}, "misses": 0,
 "external_calls": 0, "network_blocked": 0, "unused_entries": 0,
 "tool_sequence": ["search", "read_file", "run_tests"], "same_tool_sequence": true, "identical": false,
 "divergences": [{"kind": "request_changed", "type": "model", "name": "gpt-4o", "span_path": "model:gpt-4o",
   "position": 0, "entry": 0, "differences": [{"path": "messages[1].content",
   "recorded": "fix the failing test", "replayed": "fix the flaky test"}]}]}
```

| Divergence | Meaning |
| --- | --- |
| `request_changed` | served by position; `differences` lists the changed request fields |
| `unrecorded_call` | a miss, with the policy that handled it |
| `unused_recording` | the recording has a call the replayed agent never made |
| `network_blocked` | the agent tried to reach a non-loopback host during an offline replay |

`agent-tracer replay` prints a summary, writes the JSON with `--report` or `--json`, returns the
agent's exit code, and returns 3 with `--fail-on-divergence` when anything diverged.

## Privacy

Stored requests, responses, chunks, tool arguments, results and error messages go through the
same redaction as trace events ([REDACTION.md](REDACTION.md)): `AGENT_TRACER_REDACT` or
`--redact off|secrets|strict`. Fingerprints are taken before redaction, so a replay still
matches exactly; they are one-way hashes. A replay serves the redacted values, so an agent that
needs a masked value gets `[REDACTED:...]` back. `--no-requests` (`store_requests=False`) keeps
only the shape of each request (model, message count, last role, tool names) instead of the
prompt; responses must be stored for replay to work. Cassette files are written with mode 0600.
A cassette holds prompts and outputs: treat it like the trace store, and check it before you
commit it as a test fixture.

## A cassette from a captured trace

`agent-tracer cassette from-trace SESSION_ID [--db PATH]` builds a tool-only cassette from the
`tool.before` arguments and `tool.after`/`tool.error` results of a captured run (the same pairing
as [recorded tool replay](INVESTIGATION.md)). Model calls are not in a trace in full, so replay
that cassette with tools only, or record the run again for models too.

## Limits

- The command after `--` must start Python 3.10+ with its start-up hook (`sitecustomize`); the
  CLI refuses `python -I`, `-S` and `-E`. Only the first Python process of the command is
  recorded or replayed; subprocesses the agent starts run untouched, and a second Python
  process started directly by the command is refused under replay.
- Only the OpenAI and Anthropic SDK calls listed above and hooked tools are replayed. Other
  HTTP clients (LiteLLM, `google-genai`, raw `httpx`) are not; under an offline replay their
  connections are refused and reported as `network_blocked`.
- A streamed request that also asks for the raw HTTP response is passed through when recording
  and cannot be replayed (it shows as an unused recording).
- Tool results are stored as JSON-like data; objects without `model_dump` become their type name.
- Replayed SDK responses are rebuilt as SDK objects when the SDK is installed, else as
  read-only records with attribute and key access.
- Concurrent calls that differ in order between runs match by fingerprint; if their requests
  also changed, position matching follows request order.
- Only one cassette can be active per process.

Design: [docs/design/2026-12-21-record-replay.md](design/2026-12-21-record-replay.md).
