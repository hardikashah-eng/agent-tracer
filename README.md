# agent-tracer
Tooling to debug on going agent sessions 

# Agent Tracer — live agent debugger

A working FastAPI + WebSocket + React debugger. **Python 3.10+ and Node 20+**.

## Installation and usage guide

See [Getting started](docs/GETTING_STARTED.md) for setup on macOS/Linux/Windows,
a debugging walkthrough, Python integration, sidecar embedding, potential RCA,
and troubleshooting.

## Investigation workspace v0.9

[Run comparison, durable traces, recorded replay, regression export, and infrastructure trials](docs/INVESTIGATION.md) are now available. See the guide for execution boundaries and examples.

## Quick start: one command

```bash
pipx install git+https://github.com/hardikashah-eng/agent-tracer   # or: pip install .  in a checkout
agent-tracer open
```

One process serves the API, the WebSocket and the built UI on http://localhost:8000
(the next free port if 8000 is taken) and opens your browser. Traces are kept in
`~/.agent-tracer/agent-tracer.sqlite3` (`--db` or `AGENT_TRACER_HOME` to change).
The install builds the UI when Node 20+ is present; release wheels already contain it.
`agent-tracer serve` skips the browser. The server has no authentication, so it binds to
127.0.0.1 unless you pass `--allow-remote`. Design: [docs/design/2026-12-12-one-command-open.md](docs/design/2026-12-12-one-command-open.md).

## Start (development, two terminals)

Terminal 1 (from repository root):

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
uvicorn backend.main:app --reload --port 8000
```

Terminal 2:

```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173**. Click **New run** with *Pause at agent start* checked, then use **Step** or **Resume**. Add `tool.before` breakpoints to stop before tools. The API is documented at http://localhost:8000/docs.

To serve the compiled UI directly from FastAPI: `cd frontend && npm run build` (or `python tools/bundle_ui.py`), then visit http://localhost:8000.

## What did my last runs do?

`python -m backend.overview` lists recent runs newest first with status, duration, model and
tool calls, errors and a one-line headline (`Failed after 1m 15s: …; first in search: upstream
timeout`). Filter with `--status`, `-q`, `--errors`, `--since-hours`; API `GET /api/overview`.
See [docs/SESSION_OVERVIEW.md](docs/SESSION_OVERVIEW.md).

## Replay a bad run offline

`agent-tracer record -- python my_agent.py` saves every OpenAI/Anthropic call and `@tool` call to a
cassette; `agent-tracer replay RUN_ID -- python my_agent.py` runs the agent again with the recorded
answers, offline and at no model cost, and reports where it now asks something different. Python:
`with backend.cassette.replay(run_id): ...`. See [docs/REPLAY.md](docs/REPLAY.md).

## Integrate with your own harness

```python
from backend.tracer import tracer

s = tracer.create()
# In your async agent loop:
await tracer.checkpoint(s, 'llm.before', 'my-model', {'messages': messages})
response = await call_model(messages)
tracer.emit(s, 'llm.after', 'my-model', {'response': response})
await tracer.checkpoint(s, 'tool.before', tool_name, {'arguments': arguments})
result = await call_tool(tool_name, arguments)
tracer.emit(s, 'tool.after', tool_name, {'result': result})
```

This sample assumes the harness runs in the **same Python process and event loop** as the API. For a separate process, use the token-protected external telemetry API described below; external pause/step control is not implemented. See `backend/agent.py` for a runnable example and [the integration guide](docs/GETTING_STARTED.md#6-connect-a-separate-python-agent) for setup.

## Export to any OpenTelemetry backend

`python -m backend.otlp_export --db data/agent-tracer.sqlite3 --session <id> -o run.otlp.json`
(or `GET /api/sessions/{id}/otlp`) writes the run as OTLP/JSON GenAI spans for Jaeger, Tempo,
Phoenix, Langfuse or a collector; `--endpoint http://localhost:4318/v1/traces` sends it.
Prompts and tool output stay out unless you pass `--include-content`. See [docs/OTLP_EXPORT.md](docs/OTLP_EXPORT.md).

## Debug semantics

- `pause`: installs a temporary breakpoint; stops at the **next** cooperative checkpoint, not mid-inference.
- `step`: when paused, resumes until the **next** checkpoint.
- `resume`: clears the step budget and temporary pause breakpoint, but preserves user-defined breakpoints.
- `cancel`: cancels the sample task; in a production harness, cancellation behavior depends on the tools involved.
- Breakpoints match `kind` and `name` using shell globs; optional `contains` matches a substring in checkpoint payload.
- WebSocket sends an initial snapshot and subsequent events; clients de-duplicate by sequence number.

## Let your coding agent read its traces (MCP)

`claude mcp add agent-tracer -- python3 -m backend.trace_mcp --db data/agent-tracer.sqlite3`
gives a coding agent read-only tools to list runs, read errors and steps, search payloads,
diagnose a run and compare it with a passing one. See [docs/TRACE_MCP.md](docs/TRACE_MCP.md).

## Limits and security

Development prototype, not production-hardened: SQLite-backed captured session storage, no authentication, pattern-based secret redaction only ([docs/REDACTION.md](docs/REDACTION.md)), no trace retention policy, no distributed workers, and model replay only from recorded cassettes ([docs/REPLAY.md](docs/REPLAY.md)). The example agent deliberately simulates LLM/tool calls and reports synthetic token counts. Never expose the server publicly or send secrets in trace payloads. The `step` control is checkpoint-level stepping, not Python source-line stepping or stepping inside model inference. Captured sessions survive restart; unfinished runs become interrupted and cannot resume.

## Context Evolution Explorer

The React UI includes a stacked context-growth chart and before/after message diff. The backend emits `context.snapshot` events immediately before sample model calls, with message IDs, roles, category, provenance, approximate token counts and a separate copy of stored agent state. Select two snapshots to compare added/removed/modified messages.

To integrate a real model call, import `snapshot_context` from `backend.context` and call `snapshot_context(tracer, session, 'model-name', actual_outbound_messages, agent_state)` **after constructing the final prompt and before the provider API call**. Provide stable message IDs, optional `category` and `source` fields for accurate diffs. The demo uses estimated token counts; replace with the model tokenizer/provider usage for precise numbers. Do not capture secrets or sensitive user data without appropriate redaction, access control and retention rules.

## Context Efficiency Analyzer (v0.3)

The React UI now includes a **Context Efficiency Analyzer** beneath the Context Evolution Explorer. It updates as WebSocket events arrive, showing estimated prompt tokens per model call, tool-result share, cumulative prompt size, configurable oversized-tool warnings, disappeared messages, overlapping text, and tool results without attributed inclusion in subsequent prompts. The backend exposes `GET /api/sessions/{id}/efficiency` for structured analysis.

These are **heuristics**, not provider-billed token counts or proof of wasted context. The unused-result check depends on correct `source` provenance, and removed messages may represent intentional compaction. The example agent remains simulated. The API has no authentication and should be used only in a trusted local development environment; context snapshots may contain sensitive prompts and tool output.


## Token and cost totals

`python -m backend.usage --db data/agent-tracer.sqlite3` (or `GET /api/sessions/{id}/usage`)
adds up provider-reported tokens per model and per tool, with reported `cost_usd` or a cost
inferred from your own price table (`AGENT_TRACER_PRICES`). See [docs/USAGE_COST.md](docs/USAGE_COST.md).

## Context Influence Lab (v0.4)

This release adds `GET /api/sessions/{id}/provenance`, which builds an **observed-in-prompt** bipartite graph from captured snapshots, and `POST /api/sessions/{id}/experiments` with `{ "snapshot_seq": 5, "remove_ids": ["tool-0"], "trials": 30, "seed": 7 }`. The React panel lists provenance and runs paired sample ablations. Experiment events are streamed over the existing WebSocket.

**Critical limitation:** the ablation experiment uses a documented deterministic **surrogate policy** with synthetic outcomes, not the actual agent or model. It demonstrates the experiment workflow, not causal influence in a real LLM. To support real replay, implement provider/tool recording, forkable state checkpoints, side-effect isolation, and repeated matched model invocations. Provenance edges show prompt inclusion only. IDs/hashes help distinguish modified content; the graph is in-memory and has no access controls.


## v0.5 — Live sidecar and external telemetry

Open **http://localhost:5173/sidecar.html** to use a compact resizable developer panel. Embed it beside your harness using an iframe (example below). The UI offers live event graph, event inspection, context growth, pause/step/resume for cooperative sessions, and session selection.

```html
<div style="display:grid;grid-template-columns:minmax(0,1fr) 400px;height:100vh">
  <main id="your-agent-ui">Your harness UI</main>
  <iframe title="Agent Tracer" src="http://localhost:5173/sidecar.html" style="width:100%;height:100%;border:0"></iframe>
</div>
```

External Python harnesses can stream events through the token-protected ingestion API:

```bash
export AGENT_TRACER_INGEST_TOKEN='replace-with-a-long-random-local-token'
uvicorn backend.main:app --port 8000
# separate terminal, same token and repository root
python -m examples.external_agent
```

The standalone Python client is in `backend/external_client.py`. Create an external session with `POST /api/external/sessions`, then send `{kind,name,payload}` to `POST /api/external/sessions/{id}/events` using `X-Tracer-Token`. WebSocket subscribers receive events live. External ingestion is **telemetry-only**; it cannot pause or step the remote harness. Only cooperative in-process harnesses can honor debugger controls.

**Security:** The ingest token protects only the two external write endpoints. The other API and WebSocket endpoints remain unauthenticated, so this is a local trusted-development prototype; do not expose it on a shared network or embed it on untrusted origins. Redact sensitive payloads before sending. CORS and iframe framing need production hardening.

## v0.6 — Potential root-cause diagnosis

Click **Diagnose current run** in the debugger or sidecar, or call
`GET /api/sessions/{id}/diagnosis`. This read-only endpoint works for running,
paused, completed, and failed sessions. Reports describe the captured trace
through `analyzed_through_seq`; rerun diagnosis when new events arrive.

The local rule engine ranks explicit errors/timeouts first, repeated identical
tool requests and removed system/developer messages next, and unattributed
tool results last. Each hypothesis includes observations, event references,
next checks, and missing evidence. Evidence buttons scroll to captured events.
No signals means insufficient evidence, not a healthy-run certification.

Instrument `tool.before` with `payload.arguments`, explicit failures with
`payload.error`, `payload.exception`, `payload.success=false`, or
`payload.status=failed/error`; emit context snapshots with stable message IDs
and `source` attribution. Include node ID, binary/BSP version, request IDs,
and timeout settings in error payloads for manual infrastructure investigation.
These metadata do not automatically prove a node or binary caused a failure.

This release uses deterministic local rules only: no LLM, external log queries,
automatic remediation, or real model replay. Confidence is labeled heuristic,
never a calibrated probability. Repeated calls can be intentional; removed
instructions can be replaced; missing attribution does not prove an omitted
result. The existing local-only API security limitations still apply.

Validation: `python -m pytest -q`; `cd frontend && npm ci && npm run build`.




### Execution flame chart

Both the main debugger and sidecar include an interactive flame chart. Call bars use
actual start/end timestamps; explicit `parent_call_id` links determine nesting, and
overlapping calls get separate lanes. Click a bar to inspect inputs and outputs or
select its start/end event in the existing inspector. Zoom and search help with long traces.
Errors are marked; incomplete calls extend only to the last recorded event.

The measure selector also supports reported tokens (`payload.tokens` or `payload.usage`)
and USD cost (`payload.cost_usd` on the completion event). These views use metric widths,
not elapsed time. Missing measurements remain unavailable, rather than being estimated.
The timing summary reports observed calls and does not infer root cause or a critical path.
Unmatched events, including debug pauses and ambiguous legacy completions, remain
accessible in the markers list. For concurrent calls with the same name, supply unique
`call_id` values on both boundaries; supply `parent_call_id` on the start event for nesting.
No automatic retry relationship or dependency inference is performed.

Run chart layout tests with `cd frontend && npm test`.


### Live and recorded operation insights

Click any flame-chart call to open Overview, Tokens & cost, Content, Context changes,
and Decision evidence. The drawer updates when new events arrive and provides the
same analysis when opening a recorded candidate trace in Investigation workspace
(or selecting a saved session in the sidecar). No model or tool execution is required
for recorded analysis.

Usage supports `tokens`/`usage`, input/output aliases, provider total tokens, cached
input details and reasoning output details. Cached/reasoning counts are subsets.
USD cost is read from `cost_usd`; absent data is never priced or estimated.
Explicit plans, decisions, explanations, rationale, reasoning summaries and validation
fields are shown with source event links. Hidden chain-of-thought is not exposed.
Prompt snapshots linked by call ID are preferred; legacy nearest-preceding snapshots
are labeled unverified. Context changes compare with the previous recorded snapshot,
which may belong to another concurrent call. Character-based context contributions
are labeled estimates and are separate from reported usage.


### Interactive UI sample

Try the [standalone flame-chart and insights sample](docs/samples/flame-insights.html).
On GitHub, use **Download raw file**, then open the saved HTML in your browser.
It works offline without installing dependencies or running the backend.

Click operation bars, switch elapsed-time/token/cost views, and explore the five
insight tabs. All data is synthetic. The live/recorded selector illustrates viewing
modes and does not connect to a running agent. This is an illustrative sample, not
a screenshot or a replacement for the full debugger.

### Goal alignment and source provenance

Flame-chart calls now have green/red/amber alignment indicators and a **Goal &
provenance** detail tab in both live and recorded views. The first `agent.start`
event anchors the original goal: `payload.goal = {"id":"g1","text":"Fix login tests"}`.
Goal changes require a new run; later payloads cannot overwrite that anchor.

Capture source metadata on each prompt message: `source_id`, `source_type`,
`source_event_seq`, and `goal_ids`. `snapshot_context(..., call_id="call-1", goal=...)`
retains these fields and adds a SHA-256 content version. Pass the same call ID on
both LLM boundaries. Completion events can include `supporting_source_ids` and:

```json
{"goal_alignment":{"goal_id":"g1","assessor":"scope-validator",
"evidence_source_ids":["test-report"],"checks":[
{"name":"Only approved files modified","passed":true}]}}
```

Green means all supplied checks passed with an explicit original-goal match and
linked, resolvable source evidence. Red signals failed reported checks or a
mismatched goal ID. Amber marks incomplete/unverified evidence; gray means no
assessment. Colors describe reported evidence, not an independent semantic judge
or a security guarantee. Existing traces without this instrumentation remain gray.
A token-size composition percentage is not causal influence. The current version
does not run an LLM drift judge, infer hidden reasoning, or automatically block actions.

Run `python -m examples.goal_provenance_demo`, then open its recorded session to
see synthetic green/red examples. Implement actual checks in your harness before
using alignment signals operationally. Browser interaction testing remains pending.

## Label what you find

Click a call in the flame chart and open **Labels** to mark it correct or wrong, or add any
name and value (`quality: 0.4`, `root_cause: bad-tool-args`). Labels are stored beside the
trace; `python -m backend.labels export` writes them as JSON Lines. See [docs/LABELS.md](docs/LABELS.md).

## v1.0 — Harness Advisor (cross-session recommendations)

The advisor reads **many** captured sessions and reports where time and input
tokens go, which work is wasted, which calls keep failing, and **what to change**.
For example, it can suggest moving a paginated third-party MCP to code mode,
deferring unused tool schemas, or adding a retry guard. Every recommendation
carries estimated per-session savings, evidence links, and the **lever owner**:
harness, gateway, server owner, or vendor request. For third-party MCP servers
you cannot change (for example a vendor's Bitbucket or Jira server), only levers
you control are suggested.

```bash
python -m examples.advisor_demo        # writes synthetic sessions to examples/advisor/sessions/ + the sample report
python -m backend.advisor examples/advisor/sessions/*.json \
    --catalog examples/advisor/catalog.json --format html -o advisor-report.html
python -m backend.advisor --db data/agent-tracer.sqlite3 --format md
python -m backend.advisor otel-export.json --otel --format json   # OTLP/JSON GenAI + MCP spans
```

API: `GET /api/sessions/{id}/advisor` and `GET /api/advisor?session_id=a&session_id=b`
(all captured sessions when omitted). Set `AGENT_TRACER_TOOL_CATALOG` to a catalog
JSON to add ownership, transport, read/write kind and schema cost.

Design, detectors, the third-party MCP playbook and limitations are in
[docs/HARNESS_ADVISOR.md](docs/HARNESS_ADVISOR.md). See the
[sample report](docs/samples/advisor-report.html); download the raw file to view it
offline. Findings are deterministic heuristics; validate top recommendations with
paired trials before adopting them.

### v1.1 — Judge, dashboard, verification and savings ledger

- **Dashboard panel:** the main debugger now has a **Harness Advisor** panel with
  stacked token-budget and latency charts, a per-session turn composition chart
  and latency waterfall, a sortable tool scorecard, recommendations, and the
  ledger. Click **Analyze sessions**.
- **Optional LLM judge:** judges tool-selection quality and semantic result usage
  on a sample of calls. Configure `AGENT_TRACER_JUDGE=openai|anthropic`,
  `AGENT_TRACER_JUDGE_MODEL`, `AGENT_TRACER_JUDGE_URL` and
  `AGENT_TRACER_JUDGE_API_KEY`. OpenAI-compatible endpoints include on-prem vLLM.
  Excerpts are truncated and redacted; verdicts are cached and labelled `llm_judge`.
- **Verification plans:** paired-trial plans for the top recommendations, with
  hypothesis, primary metric, sizing, guardrails and the metadata to tag runs
  with. Plans are evaluated automatically when tagged sessions exist.
- **Savings ledger:** **Mark applied** records a baseline. Later sessions show
  whether the saving was realized, partial, had no effect, or regressed.

Details are in [docs/HARNESS_ADVISOR.md](docs/HARNESS_ADVISOR.md) sections 4–7.
`python -m examples.advisor_demo` now also simulates a retry-guard rollout
(ledger: realized) and a code-mode paired trial (verdict: confirmed).

## v1.2 — ISO 26262 rule pack (evidence checks for agent-written code)

Checks each captured session for the evidence an ISO 26262 process expects
when an agent changes safety-related code: requirement traceability,
verification **after the agent's last edit** (tests, qualified static
analysis, coverage targets per ASIL), an independent review, and a record of
the agent configuration. Because it sees the whole trajectory, it also flags
what a diff cannot show: a test edited right after it failed, warning
suppressions added, assertions removed or tests disabled, and reruns until a
test passes.

```bash
python -m examples.safety_demo
python -m backend.safety examples/safety/sessions/*.json --manifest examples/safety/manifest.json --requirements examples/safety/requirements.json
python -m backend.safety --db data/agent-tracer.sqlite3 --manifest safety.json --require-review   # CI gate
```

Exit code `1` fails the gate. API: `GET /api/sessions/{id}/safety` with
`AGENT_TRACER_SAFETY_MANIFEST` set. Each report states whether it supports the
TD1/TCL1 tool-confidence argument (ISO 26262-8 §11) and carries hash digests
of the trace, manifest and findings. This is evidence for your functional
safety assessor, not a compliance certificate. Manifest format,
instrumentation contract and rules are in
[docs/ISO26262_RULE_PACK.md](docs/ISO26262_RULE_PACK.md); see the
[sample report](docs/samples/iso26262-report.md).

### v1.3 — Requirement cross-checks and a pre-edit gate

With `--requirements requirements.json` (or `AGENT_TRACER_REQUIREMENTS`), cited
requirement IDs are checked against a frozen requirements baseline: unknown
IDs, unapproved requirements, edits outside the component the requirement is
allocated to, and implemented requirements with no passing linked test are
flagged. Each edit takes the higher of its path ASIL and its requirement's
ASIL, so the requirement drives the gates. Convert a Jira REST export with
`python -m backend.safety.requirements`. A Claude Code `PreToolUse` hook
(`python -m backend.safety.hook`) and `POST /api/safety/preflight` refuse edits
to safety-related code before they happen when the session has no valid
requirement. See
[Requirements cross-check](docs/ISO26262_RULE_PACK.md#requirements-cross-check) and
[Pre-edit gate](docs/ISO26262_RULE_PACK.md#pre-edit-gate).

### Evidence Pack (schema v0)

One JSON record per AI-assisted change: the commits and PR, the agent and its configuration,
prompts, tool calls and edits in order, verification and reviews, requirement trace links,
check results, and a content digest. The schema is pinned by SHA-256 and validates offline
with no extra dependency. Each field has a proposed mapping to an ISO 26262-8 work product;
the pack is evidence for an assessor, not a certificate.

```bash
agent-tracer evidence validate examples/evidence/full.json   # or python -m backend.evidence validate ...
agent-tracer evidence digest pack.json -o sealed.json        # fill integrity.content_sha256
```

See [docs/evidence-pack.md](docs/evidence-pack.md).

## v1.4 — HIL performance gates (PERF rule pack)

Checks that an agent's change still fits the hardware it runs on. While the
session runs, each edit gets a **predicted HIL impact** from risky patterns
(allocation, locks, host/device copies, extra kernel launches, logging…),
the changed function's share of task time in the baseline profile, and the
task's remaining budget headroom. The prediction picks the **HIL scope**: none
pre-merge for low risk, targeted scenarios for medium, the full suite for high.
The gate then judges the **HIL measurement**: candidate vs main on the target
rig, with confidence intervals, absolute budgets, output equivalence, and
checks that the agent did not edit its own budgets or measure on the wrong
hardware or build. Predicted-vs-measured outcomes calibrate the predictor.

```mermaid
flowchart LR
    agent(["Coding agent"])
    pred["<b>HIL-impact predictor</b><br/>flags risky diffs"]
    dev["Dev box<br/>seconds"]
    sim["Target simulator<br/>minutes"]
    hil[("HIL farm<br/>real ECU/SoC, ~30 min")]
    gate{"Budget gate"}
    merge["Merge with<br/>evidence record"]

    agent --> pred --> dev --> sim --> hil --> gate
    gate -- "in budget" --> merge
    gate -- "regressed: profile diff back to agent" --> agent
    pred -. "picks scenarios" .-> hil

    classDef predictor fill:#ffd8b8,stroke:#c46a2b,color:#000
    class pred predictor
```

```bash
python -m examples.perf_demo
python -m backend.perf examples/perf/sessions/*.json --manifest examples/perf/manifest.json --profile examples/perf/baseline-profile.json
python -m backend.perf.plan --diff change.diff --manifest perf.json --profile baseline.json   # score one candidate change
```

API: `GET /api/sessions/{id}/perf`, `POST /api/hil/impact`. Rules, manifest
and events are in [docs/HIL_PERF_GATES.md](docs/HIL_PERF_GATES.md); the HIL farm
tool spec is in [docs/HIL_RUNNER_MCP.md](docs/HIL_RUNNER_MCP.md); see the
[sample report](docs/samples/perf-report.md).

## v1.5 — Running HIL from the agent loop

One command takes a change from "the PERF gate says it needs HIL" to a verdict:
`python -m backend.hil run` reads the working tree from git (uncommitted and
untracked files included), decides whether HIL is needed, builds for the target
with a content-addressed build id, submits the planned scenarios to the HIL
runner, retries rig failures on another rig, evaluates the result with the PERF
rules, records `hil.plan`, `build.completed` and `hil.result` into agent-tracer,
and returns a short summary with the next step. `--background` returns a job id
so the agent keeps working; finished results are reused for the same build.

```bash
python -m backend.hil check               # impact + plan, no rig time
python -m backend.hil run --background    # submit if needed
python -m backend.hil wait                # verdict, regressed metrics, profile diff path
```

Claude Code hooks (`python -m backend.hil.hook stop|pretool`) stop the agent
from finishing or pushing while a change needs HIL and has no passing result.
The same commands are exposed as MCP tools (`python -m backend.hil.mcp_server`),
a mock farm lets you try the loop before the real farm is wired up, and the
[`hil-loop` skill](skills/hil-loop/SKILL.md) teaches the agent the workflow. See
[docs/HIL_AGENT_LOOP.md](docs/HIL_AGENT_LOOP.md).

### v1.6 — HIL impact suggestions

`python -m backend.hil suggest` turns each risky pattern the predictor flags
into ranked remedies (preallocate, ring buffer, lock-free queue, keep data on
the device, fuse kernels…), each with the predicted impact after applying it,
the trade-off, and how to prove it is safe. Flags inside the functions a failed
HIL run named are listed first, and a failed `hil run` prints the top
suggestion. `--llm` adds LLM-written patches that are kept only if they apply
cleanly, score lower and pass the project's verify command in a throwaway
worktree. `--applied` records what was applied so later HIL results confirm or
refute each remedy. Also as `hil_suggest` (MCP), `POST /api/hil/suggest`, and
`--format md` for PR review comments. See [docs/HIL_SUGGESTIONS.md](docs/HIL_SUGGESTIONS.md).
