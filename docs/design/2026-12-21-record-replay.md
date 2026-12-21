# Record and replay model and tool responses

Date: 2026-12-21 · Status: proposed · Backlog: TRC-17 (P0, "May: Traces to tests")

## Problem

A developer who finds a bad agent run cannot run it again. The model answers differently the
next time, the tools see a changed world, and every attempt costs tokens. agent-tracer can show
the bad run, but not reproduce it, so a fix cannot be checked against the run that motivated it
and a bad run cannot become a test.

What exists today is close but not enough:

- `backend/replay.py` replays **tool** responses from a trace into trusted application code,
  fail-closed, but it checks recorded response contracts only; it does not run the agent's own
  decisions and knows nothing about model calls.
- `backend/causal.py` replays a deterministic surrogate, not the agent or the model.
- `backend/instrument` hooks the OpenAI and Anthropic SDKs, but only to observe calls, and by
  default records no content.
- The README's limits say "no deterministic model replay".

## Backlog item and goal

TRC-17: "Record and replay model and tool responses".

- Verification: replay produces the same tool sequence every time in tests.
- Validation: a recorded bad run replays offline at no model cost.

Repository goal (owner's words): the best tracing and analysis tool for developers, on laptops
or in the cloud. Record and replay turns a trace from something you read into something you can
rerun, which is what the "Traces to tests" milestone needs.

Comparable tools: HTTP cassette libraries such as VCR.py (https://github.com/kevin1024/vcrpy)
record raw HTTP exchanges and match them by URL and body, which breaks on provider SDK changes,
streaming, and request bodies that differ only in volatile fields; LangGraph's checkpoint "time
travel" resumes a graph from a saved state but calls the model live again. Neither reports where
a changed agent diverged from the recording. This design records at the SDK call and tool call,
matches on a normalized request fingerprint, and reports divergences.

## Goals

- Record every OpenAI (chat completions, Responses) and Anthropic (messages) call, sync, async
  and streaming, and every hooked tool call: request fingerprint, normalized request, response
  (or chunks, or error), span path, position, and the trace `call_id` when a trace session is
  given.
- Replay those calls with no model or tool invoked: exact fingerprint first, then position
  within the same span path, then an explicit miss policy (`fail`, `passthrough`, `stub`).
- A divergence report: changed requests (with field-level differences), unrecorded calls,
  recorded calls not made, blocked network attempts; plus the replayed and recorded tool
  sequences.
- Offline by default during replay: non-loopback connections and DNS lookups are refused.
- Stored payloads redacted with `backend/redact.py`, the same rules as trace events.
- `agent-tracer record|replay -- python my_agent.py` and `with record(...)` / `with replay(...)`.
- No new runtime dependencies; no change to the trace store schema.

## Non-goals

- Replaying arbitrary HTTP (LiteLLM, `google-genai`, raw `httpx`): each needs its own hook.
- Replaying side effects of tools that are not hooked; isolation is by dependency injection,
  not an OS sandbox (same boundary as `replay_workflow`).
- Forking a run at a step and continuing live from there (follow-up; this is the base for it).
- A UI panel for the report (follow-up; the report is a `cassette.report` event already).
- Model-call cassettes from existing traces: traces do not hold full responses.

## Design

```mermaid
flowchart LR
    cli["agent-tracer record / replay -- python agent.py"] -->|"sitecustomize in a temp dir<br/>+ env"| boot["_bootstrap.activate_from_env()"]
    api["with record(...) / replay(...)"] --> mode
    boot --> mode{"active mode"}
    sdk["SDK create() (patched classes<br/>or wrap_client)"] --> mode
    tools["@tool / call_tool /<br/>TelemetryClient.tool"] --> mode
    mode -->|record| rec["Recording: fingerprint, redact,<br/>store entry, call live"]
    mode -->|replay| rep["Replay: match exact → position → miss policy"]
    rec --> file[("cassette JSON<br/>~/.agent-tracer/cassettes/RUN_ID.json")]
    file --> rep
    rep --> report["divergence report<br/>+ cassette.report event"]
    rec & rep -. "optional llm.* / tool.* events<br/>(same shape as backend.instrument)" .-> tracer["tracer session / TelemetryClient"]
    rep --- guard["offline guard:<br/>socket.connect, getaddrinfo"]
```

### Modules

- `backend/cassette/fingerprint.py`: `plain()` (unclipped JSON-safe copy of SDK objects),
  canonical JSON, `model_fingerprint` and `tool_fingerprint` (SHA-256, versioned). Volatile
  parameters (`timeout`, `extra_headers`, `user`, `metadata`, `stream_options`, ...) are left
  out; a single text block equals the plain string; `None` values and empty containers are
  dropped.
- `backend/cassette/core.py`: `Cassette` (schema v1, atomic 0600 writes, validation),
  `Recording` and `Replay` modes, the SDK hook (the same provider tables and class paths as
  `backend/instrument`), `@tool`, `call_tool`, `span`, the stream proxies, `Record` (read-only
  attribute/key access to recorded dicts), SDK object revival (`model_validate`, only for
  `openai.*` and `anthropic.*` types), the offline guard and the `record()`/`replay()` context
  managers.
- `backend/cassette/_bootstrap.py`: start-up hook for the CLI child process. It loads
  `backend` normally when that is ours, and under a private module name when another package
  called `backend` is first on the path. A claim file lets only the first Python process
  activate; the variables are then removed so the agent's own subprocesses run untouched.
  Under replay, a failed start or a second Python process exits 70 rather than run live.
- `backend/cassette/__main__.py`: `record`, `replay`, `cassette show`, `cassette from-trace`;
  `backend/cli.py` hands `record`, `replay` and `cassette` to it.
- `backend/external_client.py`: `TelemetryClient.tool` now goes through `call_tool`, so
  existing external harnesses get tool replay with no change.

### Cassette entry

```json
{"index": 3, "type": "model", "name": "gpt-4o", "span_path": "tool:research/model:gpt-4o",
 "position": 0, "parent": 2, "fingerprint": "sha256:…", "call_id": "…", "provider": "openai",
 "operation": "chat.completions", "stream": false, "request": {"messages": […], "params": {…}},
 "response": {…}, "response_type": "openai.types.chat.chat_completion.ChatCompletion",
 "redacted": 0, "duration_ms": 812.4}
```

Tool entries carry `request: {name, arguments}` and `result` or `error`. `parent` is the index
of the enclosing tool entry, so calls made inside a replayed tool are marked covered instead of
unused.

### Matching

1. Exact: the earliest unused entry with the same fingerprint and type, preferring the same span
   path.
2. Position: the entry at the same position under the same span path, if unused, of the same
   name and type and, for models, the same stream flag. Reported as `request_changed` with up
   to eight field differences (paths like `messages[3].content`, values clipped to 300
   characters, redacted).
3. Miss: `fail` raises `ReplayMiss`; `passthrough` calls live (and allows the network);
   `stub` returns an empty provider-shaped answer or the caller's stub.

At the end, every entry neither used nor covered is an `unused_recording`.

## Alternatives

- **HTTP-level cassettes (VCR.py style).** Works for any client, but couples the cassette to
  the SDK's wire format and transport, needs per-provider body normalization anyway, cannot
  see tools or span structure, and would add a dependency. Rejected for the core; a raw HTTP
  hook can come later for clients without an SDK hook.
- **Store cassettes in the SQLite trace store.** Keeps one file, but cassettes are meant to be
  committed next to tests, diffed and copied between machines; a JSON file per run fits that,
  and avoids touching `storage.py`. Entries still carry the trace `call_id`.
- **Match by position only.** Simple, but any reordering (concurrent tool calls) or extra call
  shifts every later match. Exact-first keeps unchanged calls stable; position is the fallback
  that still lets a changed prompt replay.
- **Extend `backend/instrument._wrap`.** Would avoid a second wrapper, but changes a hot path
  that other work builds on; the cassette hook reuses its provider tables and payload
  extractors instead.

## Testing

`tests/test_cassette.py` (30 tests, fake SDK objects and tools, no network):

- a random-choice fake model and time-dependent tools recorded once, then replayed five times
  in-process and three times through the CLI with the same tool sequence and answer, all calls
  matched exactly, and the live model never called;
- miss policies `fail`, `stub`, `passthrough`, and an unknown policy rejected;
- divergence report: a changed prompt (position matches with the field difference), an agent
  that stops early (unused recordings), the report file and the `cassette.report` event;
- entries keyed to the trace's `llm.before`/`tool.before` call IDs; nested calls inside a
  replayed tool covered; sync and async streams; recorded errors raised again (429 status kept);
  raw-response requests;
- redaction of keys, bearer tokens and secret fields in requests and results, exact matching
  still working after redaction, `store_requests=False` keeping prompts out, file mode 0600;
- no network: `socket.socket.connect`, `connect_ex` and `getaddrinfo` patched to fail across
  three replays; the offline guard blocks a remote address and a DNS lookup but allows loopback
  and is removed afterwards;
- SDK class patching and restoring, `TelemetryClient.tool`, a tool-only cassette from a
  captured trace, cassette validation, nested activation refused;
- CLI: record/replay/show, `--fail-on-divergence` exit 3, a shadowing `backend` package,
  refusing `python -S`, detecting a child that skipped the hook (exit 70), refusing a second
  Python process under replay (exit 70), `agent-tracer`
  dispatch and `python -m backend.cassette`.

## Risks

- **Privacy.** A cassette holds prompts, outputs and tool data. Mitigations: the repo's
  redaction on every stored payload, `--no-requests`, 0600 files, docs telling users to review
  a cassette before committing it. Redaction is pattern-based (see REDACTION.md); fingerprints
  hash the unredacted request, which is one-way but could confirm a guessed prompt.
- **Replay going live by accident.** Mitigated by the default `fail` policy, the offline
  guard, fail-closed start-up (exit 70), refusing `-I/-S/-E`, and the claim file. A child that
  starts through a shell with `-S` is detected only afterwards; documented.
- **SDK drift.** Revived SDK objects use `model_validate` on the recorded JSON; if validation
  fails the response comes back as a `Record`. Fingerprints are versioned; a cassette from
  another fingerprint version is refused with a message to record again.
- **Global patching.** The socket guard and SDK patches are process-wide for the duration of
  the block; only one cassette can be active per process.
- **Framework raw responses.** LangChain asks the OpenAI SDK for raw responses; handled with a
  `.parse()` stand-in, verified with fakes only.

## Follow-ups

- Fork from a step: replay up to step N from the cassette, then continue live (Month 2
  "fork and branch").
- UI: show a replay report beside the original run, and a "Replay offline" button that
  prints the command.
- Hooks for LiteLLM and `google-genai`; LangChain tool callbacks for tools that are not plain
  functions.
- `pytest` fixture (`@pytest.mark.cassette('bad-run-42')`) so a bad run becomes a regression
  test in one line.
- Export a cassette as a regression fixture together with `backend/replay.py` assertions.
