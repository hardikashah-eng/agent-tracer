# One trace tree across agents: W3C trace context stitching

## Problem

Multi-agent runs are recorded as unrelated sessions. An orchestrator in LangGraph that hands a
task over A2A to a researcher in CrewAI, which delegates to a coder, leaves three sessions in
agent-tracer with nothing that says one caused the other. A developer debugging the coder's
failed test has to guess which orchestrator run it belonged to, and cannot see the cost or the
timing of the whole run. The OTLP importer already groups spans by trace ID, but only inside one
export; sessions recorded by the SDK, the external client or the importers never join up.

## Backlog item and goal

- **TRC-11 (P0)**, roadmap "Mar: Multi-agent traces": *One trace tree across agents and
  frameworks (W3C context, A2A handoffs)*. Depends on TRC-05 (OTLP ingest endpoint, open in
  PR #42).
  - Verification: a fixture with 3 agents and 2 frameworks renders as one tree.
  - Validation: a 3-agent run shows every handoff in one tree.
- This change is the part of TRC-11 that stands alone on main: W3C `traceparent` parsing and
  generation, stitching of recorded sessions into one tree, and a CLI and API to read it. It
  needs nothing from TRC-05: sessions from the SDK, the external client and the existing
  `/api/external/otlp` importer all take part. Spans arriving through PR #42's `/v1/traces`
  receiver can join once that lands (see follow-ups).
- Product goal: the best tracing and analysis tool for developers, on a laptop or in the cloud.
  Multi-agent systems are where traces are hardest to read today; one tree is the base for
  TRC-13 (branching-run view) and TRC-12 (AgentMesh WAL importer).

## Goals

- Parse and emit `traceparent` exactly as W3C Trace Context section 3.2 defines it, with no
  dependency.
- Let a called agent join its caller's trace with one metadata key, through every existing
  ingest path (in-process `tracer.create`, `/api/external/sessions`, which only takes string
  metadata), with no schema or storage change.
- Let a caller compute the header for a handoff locally, without a round trip to the server.
- Stitch sessions recorded by different frameworks, including OTLP imports, into one tree with
  every handoff listed, deterministically and regardless of input order.
- Never fail on bad input: malformed headers are ignored (as the spec says), unresolvable links
  and cycles become warnings.

## Non-goals

- A UI view (TRC-13 is the branching-run view and will read this API).
- `tracestate`, baggage, or the W3C `traceresponse` header.
- Changing the OTLP importer or receiver (open PR #42 rewrites that code).
- Writing anything: the tree is computed on read.
- Propagating context automatically inside frameworks (auto-instrumentation can call
  `traceparent_for` later).

## Design

`backend/trace_tree/` (new package):

- `w3c.py`: `parse_traceparent` (lower-case hex, version `ff` and all-zero IDs refused, version
  `00` exactly 55 characters, later versions may carry extra `-` fields), `format_traceparent`,
  `session_trace` (trace ID, its source, parent span), `call_span_id`, `traceparent_for`
  (caller side) and `child_metadata` (called side).
- Trace ID of a session: from its `traceparent` metadata if valid; else the session ID when it
  already is 32 hex characters (the tracer's own `uuid4().hex` IDs are), else a SHA-256 of it.
  No stored state, so every existing session has a stable trace ID today.
- Span ID of a call: the call ID when it already is a span ID (OTLP imports keep span IDs as
  call IDs), else SHA-256 over `span:{session}/{call}`, cut to 16 hex. Deterministic, so a
  caller can compute it before sending.
- `tree.py`: `build_traces(session_bodies)` indexes every call's span ID, links each session
  whose `traceparent` names a recorded call (same trace ID first; span ID alone when the caller's
  trace ID was derived), refuses links that would close a cycle, and builds nested nodes:
  session → calls (by `parent_call_id`) → called sessions under the call that handed off.
  Sessions that share a trace ID without a link become sibling roots. Each trace lists its
  sessions, agents (metadata `agent`/`agent_name`/`service.name`/`name`, else the first `agent.*`
  event name), frameworks (metadata `framework`, else `source`), handoffs, call count and
  warnings.
- `render_text` prints an ASCII tree. `python -m backend.trace_tree` reads JSON files or the
  SQLite store, read-only, and by default shows only traces that crossed agents.
- `backend/main.py`: `GET /api/traces`, `GET /api/traces/{trace_id}`,
  `GET /api/sessions/{id}/trace`, placed beside `/api/experiment-plan`, away from the hunks
  open PRs change. Analysis sessions are left out, as in the usage and advisor routes.

## Alternatives considered

- **Explicit `parent_session_id` / `parent_call_id` metadata.** Simpler to match, but agent-
  tracer-specific: an A2A server would have to know it is talking to an agent-tracer client.
  `traceparent` is already on the wire in OTel-instrumented stacks and needs no new vocabulary.
- **Rewrite sessions into one merged session at ingest.** Gives one session ID per run, but
  loses each agent's own status, breakpoints and replay, and needs a storage change that would
  collide with the Postgres work in PR #39.
- **Store a trace ID column.** Faster lookups at scale, but needs a migration in SQLite and
  Postgres; computing on read is fast enough for a laptop store and can be cached later.
- **Use the first 16 hex characters of a 32-hex call ID as its span ID.** Cheaper, but two
  sessions' call IDs could share a prefix; hashing with the session ID avoids that.

## Testing

- `tests/test_trace_tree.py` (runs here, 30 tests): header grammar (spec example, upper case,
  zero IDs, `ff`, length rules, future versions), span-ID derivation, `child_metadata`,
  a three-agent run through a real `Tracer` with an OTLP-imported orchestrator, two CrewAI
  agents and an unrelated session (one tree, every handoff, two frameworks, input-order
  independence), unresolved and ambiguous parents, cross-trace headers, session and call
  cycles, malformed bodies, default redaction keeping the header, the bundled example, and the
  CLI on files and on a SQLite database.
- `tests/test_trace_tree_api.py`: the three HTTP routes with FastAPI's `TestClient` (needs
  FastAPI; runs in CI).
- Example: `examples/trace_tree/three_agents.json` (3 agents, 2 frameworks, 2 handoffs).

## Risks

- **Span-ID-only matching** could join the wrong sessions if two unrelated calls share a span
  ID. Span IDs are 64 random bits, and the loose match is only used when the caller has no
  explicit trace ID and exactly one candidate exists.
- **Strict redaction** masks digit runs that pass a card-number check; a `traceparent` with 13+
  consecutive decimal digits that pass Luhn would be masked in `strict` mode. Rare; the default
  `secrets` mode keeps the header (tested).
- **Cost on large stores**: every request rebuilds the tree from all sessions. Fine for a
  laptop; team mode on Postgres may want a cache or an index (follow-up).

## Trade-offs and assumptions

- Assumed the called agent can read the HTTP header its framework received; where it cannot,
  it can pass any `traceparent` string it was given in the A2A message metadata to
  `child_metadata`.
- Chose to refuse upper-case headers (spec grammar) rather than lower-case them; a lenient
  parser would join more sessions but could hide propagation bugs.
- Chose to show a session whose caller was not recorded as a root with a warning, not to hide
  it: it is common (a gateway traced elsewhere) and the warning explains the gap.
- The default CLI and `/api/traces` listing show only traces that crossed agents, so a store
  full of single-agent runs does not bury them; `--all` / `?all=true` shows every trace.
- No change to `backend/cli.py`, `tracer.py`, `otlp.py`, `external_client.py` or the README,
  which open PRs are changing; the routes sit in a part of `main.py` no open PR touches.

## Follow-ups

- After PR #42 (TRC-05): keep the OTLP trace ID on imported sessions (metadata `trace_id`) so
  OTLP sessions can also be called agents, and read `traceparent` from `/v1/traces` resource
  attributes.
- `TelemetryClient.handoff_headers(call_id)` once PR #38 (which edits `external_client.py`)
  merges.
- TRC-13: a branching-run view in the UI from `GET /api/traces/{id}`.
- TRC-12: AgentMesh WAL importer emitting `traceparent` metadata for its peers.
- An A2A example agent pair under `examples/` that passes the header over real HTTP.
