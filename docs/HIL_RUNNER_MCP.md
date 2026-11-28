# HIL runner MCP server — tool spec (v1)

This spec describes an MCP server that wraps a hardware-in-the-loop (HIL) farm
so a coding agent can measure its change on the target ECU/SoC. Its results
use the same schema as agent-tracer's `hil.result` event, so the
[PERF rule pack](HIL_PERF_GATES.md) can check them directly.

Rigs are scarce, so the server is asynchronous, queued and budgeted. The agent
should explore alternatives with `score_change` and the dev box or simulator,
and submit only its best one or two candidates.

## Tools

### `score_change`

Predict HIL impact of a diff and plan HIL scope, without using a rig.
Implemented by agent-tracer (`POST /api/hil/impact` or `python -m backend.perf.plan`).

| Input | Type | Notes |
|---|---|---|
| `diff` | string | Unified diff or `*** Update File:` patch |
| `functions` | object, optional | `{path: [function names]}` when hunk headers lack them |

Returns `{impact: {score, tier, tasks: [{task, score, tier, headroom, hotness, flags, scenarios}]}, plan: {tier, hil_required, scenarios, repetitions, rationale}}`.

### `submit_hil_job`

| Input | Type | Notes |
|---|---|---|
| `build` | string | Build id or artifact URI of the final code. Must match the session's `build.completed` |
| `scenarios` | string[] | From `plan.scenarios`; the server rejects unknown names |
| `repetitions` | integer | From `plan.repetitions`; capped by the server |
| `baseline` | string, optional | Defaults to the current main build. Baseline and candidate run on the same rig, alternating |
| `early_stop` | boolean, default true | Stop repeating once every metric's decision is clear (see `next_step`) |
| `priority` | `interactive` \| `batch` | Interactive jobs go first; each session has a job budget |

Returns `{job_id, queue_position, estimated_start, budget_remaining}`. It is
refused with `budget_exhausted` when the session has used its rig budget.

### `get_hil_results`

| Input | Type |
|---|---|
| `job_id` | string |

Returns `{status: queued | running | done | failed | cancelled, result?}`. A
finished `result` is the `hil.result` payload:

```json
{
  "rig": "orin-x-rig-02", "hardware": "orin-x", "firmware": "bsp-6.2.1",
  "build": "a1b2c3d", "baseline_build": "main@4f2c1d0",
  "scenarios": ["smoke_cruise", "brake_highway", "brake_emergency"], "repetitions": 5,
  "conditions": {"cpu_governor": "performance", "warmup_runs": 2, "soc_temp_c": [61, 63]},
  "outputs_match": true,
  "metrics": {"brake_10ms": {
    "latency_p99_ms": {"baseline": [7.01, 6.98, 7.02, 6.99, 7.0], "candidate": [7.03, 7.01, 7.05, 7.02, 7.04]},
    "deadline_misses": {"baseline": [0, 0, 0, 0, 0], "candidate": [0, 0, 0, 0, 0]}}},
  "profile_diff": [{"task": "brake_10ms", "function": "compute_torque", "delta_pct": 1.2}]
}
```

- `metrics` holds one sample per repetition, for baseline and candidate, per task and metric.
- `profile_diff` ranks functions by change in time, from perf or Nsight Systems. The agent needs it to fix a regression.
- `outputs_match` compares candidate outputs with the golden reference (bit-exact or within the agreed tolerance).

### `cancel_hil_job`

`{job_id}` → `{cancelled: boolean}`. Cancelled jobs return unused budget.

### `list_rigs` (optional)

Returns `[{rig, hardware, firmware, status, queue_length}]` for transparency.

## Harness responsibilities

1. Call `score_change` and record the chosen plan as a `hil.plan` event.
2. When the change is high impact on a tight task, record the options compared as an `alternative.evaluated` event.
3. After the final edit, emit `build.completed {build}`, submit the job with that build, and record the finished result as a `hil.result` event.

## Server responsibilities

- Run baseline and candidate on the same rig, alternating, with fixed clocks, warm-up runs and recorded temperature.
- Reject builds the CI system did not produce, and scenario names not in the manifest.
- Never let the agent change budgets or scenario definitions through this server.
- Keep results immutable and addressable by `job_id` for audit.
