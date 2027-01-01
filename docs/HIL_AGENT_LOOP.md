# Running HIL from the agent loop

Once the [PERF rule pack](HIL_PERF_GATES.md) says a change needs HIL, the agent
should not have to orchestrate scoring, building, submitting, polling and
reporting. `hil` does all of it in one command, records the evidence in
agent-tracer, and hooks make sure it isn't skipped.

```mermaid
flowchart LR
    done["Agent finishes a change"] --> run["hil run --background"]
    run --> decide{"Needs HIL?"}
    decide -- "no" --> clear["Cleared:<br/>nightly suite covers it"]
    decide -- "cached result" --> verdict
    decide -- "yes" --> build["Build for target<br/>build id = tree hash"]
    build --> submit["Submit planned scenarios<br/>to the HIL runner"]
    submit --> work["Agent keeps working"]
    work --> wait["hil wait"]
    wait --> verdict{"Verdict"}
    verdict -- "pass" --> clear2["Cleared to finish and push"]
    verdict -- "fail" --> fix["Read profile diff,<br/>fix or pick an alternative"]
    fix --> run
    stop["Stop / push hooks"] -. "block until cleared" .-> done
```

## Commands

```bash
python -m backend.hil check              # predicted impact + HIL plan for the working tree; no rig time
python -m backend.hil run [--background] # decide, build, submit, wait, evaluate, record
python -m backend.hil wait [JOB]         # wait for the latest (or a given) job
python -m backend.hil status [JOB]       # job list, or poll one job once
python -m backend.hil cancel JOB
python -m backend.hil gate               # exit 0 when the change is cleared
python -m backend.hil suggest [--llm]    # how to reduce HIL impact (see HIL_SUGGESTIONS.md)
```

Add `--json` for machine-readable output. MCP clients get the same commands as
tools (`hil_check`, `hil_run`, `hil_wait`, `hil_status`, `hil_cancel`, `hil_suggest`, `hil_gate`):

```json
{"mcpServers": {"hil": {"command": "python3", "args": ["-m", "backend.hil.mcp_server"],
  "env": {"PYTHONPATH": "/path/to/agent-tracer", "AGENT_HIL_PROJECT": "/path/to/project"}}}}
```

| Exit code | Meaning |
|---|---|
| 0 | pass, or HIL not required |
| 1 | the change failed on HIL (regression, broken budget, outputs differ, target crash) |
| 2 | configuration or input error |
| 3 | rig budget used up, or the farm refused the job |
| 4 | the target build failed |
| 5 | pending: still running, timed out, cancelled, or rig failures after retries |

Over MCP, codes 2–5 come back with `isError: true`, with one exception: a job
that is still on the rig when `hil_wait` times out or `hil_status` polls it
(status `pending`) is a normal result, not a tool error. Call `hil_wait` again
later; the change stays uncleared until the job finishes.

## What `hil run` does

1. **Reads the change from git.** It takes the diff against `base_ref`, including
   uncommitted and untracked files, so the agent doesn't need to commit first.
2. **Decides.** It scores the diff with the PERF predictor (patterns × hotness ×
   headroom) and records the plan as a `hil.plan` event. Low impact returns
   "not required: the nightly suite covers it".
3. **Reuses** a finished result for the same build and scope. The build id is the
   git tree hash of the working tree, so the same content always gets the same
   id, and the measured build always matches the code.
4. **Checks the budget.** Each session has `budget.jobs_per_session` rig jobs.
   Retries after rig failures don't count against it.
5. **Builds** with `build.command`, with `HIL_BUILD_ID` set, and records
   `build.completed`. A failed build exits 4 with the log tail.
6. **Submits** the planned scenarios and repetitions to the runner, with early
   stopping on.
7. **Waits** for the result, or returns the job id with `--background`. Rig
   failures (`infra_error`) are retried on another rig up to `retries` times.
   An unreachable farm is treated as transient until the timeout.
8. **Evaluates** the result with the PERF rules, records `hil.result`, writes
   `.hil/jobs/<job>/result.json` and `profile.txt`, and updates the calibration
   ledger.
9. **Summarizes** for the agent: verdict, metric changes with confidence
   intervals, blockers, the profile-diff path, and the next step.

Example output:

```
HIL FAIL for tree-38f7cd89d791 on orin-x-rig-02 (3 scenarios x 5).
- brake_10ms latency_p99_ms: +5.2% (CI +4.7% to +5.7%) — regressed
- BLOCKER PERF-002: brake_10ms latency_p99_ms regressed. ... top movers: compute_torque +20.0%.
Next: read .hil/jobs/job-123/profile.txt, fix the top mover or compare alternatives with `hil check`,
then `hil run` again. Do not edit budgets or scenario files.
Note: Rig failure (rig orin-x-rig-01: flashing timed out); retrying on another rig (attempt 2).
```

## Hooks

```json
{"hooks": {
  "Stop": [{"hooks": [{"type": "command", "command": "PYTHONPATH=/path/to/agent-tracer python3 -m backend.hil.hook stop"}]}],
  "PreToolUse": [{"matcher": "Bash|mcp__.*pull_request.*",
    "hooks": [{"type": "command", "command": "PYTHONPATH=/path/to/agent-tracer python3 -m backend.hil.hook pretool"}]}]}}
```

- **Stop:** blocks the agent from finishing while the change needs HIL and has
  no passing result, and tells it what to run. Finishing is blocked at most
  `stop_block_limit` times per build (default 2), so a farm outage can't trap
  the agent.
- **PreToolUse:** blocks `git push`, `gh pr create/merge/ready`, PR-creating
  `gh api` calls and PR-creating MCP tools until HIL clears the change. It
  stays blocked; there is no limit. A broken configuration blocks the push
  (fails closed).
- Projects without `.hil.json` are never blocked.

## Configuration (`.hil.json` in the project root)

See [examples/hil/.hil.json](../examples/hil/.hil.json) for a farm setup and
[examples/hil/.hil.mock.json](../examples/hil/.hil.mock.json) for the mock farm.

| Key | Meaning |
|---|---|
| `perf_manifest`, `profile`, `calibration` | PERF rule pack inputs (paths relative to the project root) |
| `base_ref` | What the change is compared against (default `origin/main`) |
| `build.command`, `build.artifact` | Target build; `$HIL_BUILD_ID` is substituted in the artifact and set in the build's environment |
| `runner` | `{"type": "http", "url", "token_env"}` for a farm implementing [HIL_RUNNER_MCP.md](HIL_RUNNER_MCP.md) (`POST /jobs`, `GET /jobs/{id}`, `POST /jobs/{id}/cancel`), or `{"type": "mock", ...}` |
| `budget.jobs_per_session` | Rig jobs per session (default 4) |
| `retries`, `poll_seconds`, `timeout_minutes` | Rig-failure retries, polling interval and how long `run`/`wait` block |
| `stop_block_limit` | How many times the Stop hook blocks per build |
| `tracer` | agent-tracer URL, and env vars holding the ingest token and session id, for recording events |

Add `.hil/` to `.gitignore`. It holds jobs, the result cache and the event log,
and it is excluded from the build id.

## Mock farm

`{"type": "mock"}` simulates a farm locally, so the loop and hooks can be
tried before the real farm is wired up. Each impact flag on a task worsens its
metrics by the fraction in `effects`. `infra_failures` makes the first jobs fail
with a rig error, to exercise retries. Results look like real `hil.result`
payloads.

## The `hil-loop` skill

[skills/hil-loop/SKILL.md](../skills/hil-loop/SKILL.md) teaches the agent the
loop. It covers when to check and when to run, working while a job runs, how to
read a failure, and what never to do (edit budgets, skip work, claim a pass
without one). Copy it into `.claude/skills/hil-loop/` in the project.

## Limitations

- The mock farm's effects are illustrative, not a performance model.
- `hil` serializes state in `.hil/state.json`; it is meant for one agent per
  working tree, not for concurrent writers.
- The HTTP runner expects the farm API from [HIL_RUNNER_MCP.md](HIL_RUNNER_MCP.md).
  The artifact must be fetchable by the farm, for example uploaded by `build.command`.
