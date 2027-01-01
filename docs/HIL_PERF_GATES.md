# HIL performance gates (PERF rule pack v1)

The PERF rule pack checks that an agent's change still fits the hardware it
runs on. It works in three layers:

1. **Predict** the HIL impact of each edit while the session runs, from risky
   code patterns, how hot the changed code is, and how much budget headroom
   the affected task has left.
2. **Plan** the HIL scope from that prediction, so low-risk changes skip
   pre-merge rig time and high-risk ones get the full suite.
3. **Gate** on what the rig measured: candidate vs main on the target, with
   confidence intervals, absolute budgets, and checks that the agent did not
   game the measurement.

Predictions route work. Only HIL measurements pass or fail a change.

## Overview

The pipeline from agent edit to merge. A regression goes back to the agent
with a profile diff; the predictor picks which HIL scenarios to run.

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

How the prediction reduces both the real impact and the test time:

```mermaid
flowchart TD
    edit["Agent edit"] --> score["Predict impact per task<br/>patterns x hotness x headroom"]
    score --> tight{"High impact on a task<br/>with little headroom?"}
    tight -- "yes" --> alts["Write 2-3 alternatives"]
    alts --> rank["Rank on cheap signals<br/>predictor, microbenchmark,<br/>simulator, compiler report"]
    rank --> drop["Drop options that fail tests<br/>or change outputs"]
    drop --> record["Record alternative.evaluated"]
    record --> tier
    tight -- "no" --> tier{"Tier"}
    tier -- "low" --> nightly["No pre-merge HIL<br/>nightly full suite covers it"]
    tier -- "medium" --> targeted["Affected tasks' scenarios<br/>+ smoke set, 5 reps"]
    tier -- "high / forced" --> full["Full suite, 10 reps"]
    targeted --> run["HIL run: candidate vs main<br/>same rig, early stop on clear CI"]
    full --> run
    run --> calib["Calibrate predictor<br/>confirmed / false alarm / surprise"]
    nightly --> calib
    calib -. "adjusts pattern weights" .-> score
```

The rig measures latency (p50/p99), deadline misses and jitter, CPU per core,
peak heap and stack, GPU/NPU time and memory, DRAM bandwidth, and temperature,
replaying recorded sensor logs at real rate. Baseline and candidate run on the
same rig, alternating, with fixed clocks, and outputs must match the golden
reference.

## Quick start

```bash
python -m examples.perf_demo
python -m backend.perf examples/perf/sessions/*.json --manifest examples/perf/manifest.json \
    --profile examples/perf/baseline-profile.json
python -m backend.perf.plan --diff change.diff --manifest examples/perf/manifest.json \
    --profile examples/perf/baseline-profile.json        # impact + HIL plan for one diff
```

Exit codes: `0` pass, `1` gate failed, `2` bad input. `--strict` fails on
warnings. `--calibration ledger.json --update-calibration` records predicted vs
measured outcomes.

API: `GET /api/sessions/{id}/perf` and `POST /api/hil/impact` with
`{"diff": "..."}`. Configure with `AGENT_TRACER_PERF_MANIFEST`,
`AGENT_TRACER_PERF_PROFILE` and `AGENT_TRACER_PERF_CALIBRATION`.

The HIL farm side is specified in [HIL_RUNNER_MCP.md](HIL_RUNNER_MCP.md). See
the [sample report](samples/perf-report.md).

## Predicting impact

Each code edit is mapped to the runtime tasks whose `paths` it matches, and scored per task:

```
score = pattern_risk × hot_factor × headroom_factor     (combined with static-metric growth)
```

- **Pattern risk** comes from risky constructs in added lines. Each has a weight, adjusted by calibration:

  | Pattern | Weight | Likely metrics |
  |---|---|---|
  | Host/device copy or sync (`cudaMemcpy`, `cudaDeviceSynchronize`, `.cpu()`, `.item()`) | 0.7 | latency, GPU time |
  | Heap allocation (`malloc`, `new`, `push_back`, `resize`, `reserve`) | 0.6 | latency, heap, jitter |
  | Lock or blocking wait (`std::mutex`, `lock_guard`, `sleep`) | 0.6 | latency, jitter, deadline misses |
  | Unbounded loop (`while (true)`, `for (;;)`) | 0.5 | latency, deadline misses |
  | Large stack array (≥ 1000 elements) | 0.5 | stack |
  | Extra GPU kernel launch (`<<<…>>>`, `cudaLaunchKernel`) | 0.4 | GPU time |
  | Logging in hot code (`printf`, `std::cout`, `spdlog`, `LOG(`) | 0.3 | latency, CPU |
  | Double precision (`double`, `float64`) | 0.3 | CPU, GPU time |

- **Hotness** is the changed function's share of task time in the baseline
  profile. Changed functions come from `file.edit` `functions`, diff hunk
  headers, or profiled function names in the changed lines. A function at or
  above `hot_share` (20%) gets full weight; unknown hotness counts as moderate.
- **Headroom** is the smallest unused fraction of any task budget, from the
  profile's measured metrics. Less headroom raises the score.
- **Static growth** comes from `build.metrics` events: binary size, stack,
  register spills or any metric with `{baseline, candidate}`. Growth above 5%
  adds risk.

Tiers come from the score: **low** below 0.3, **medium** below 0.6, **high** above.

## Planning HIL scope

| Tier | Pre-merge HIL | Scenarios | Repetitions |
|---|---|---|---|
| low | none: dev box and simulator only; the nightly full run covers it | — | — |
| medium | yes | the affected tasks' scenarios plus the smoke set | 5 |
| high | yes | full suite | 10 |
| full (forced) | yes | full suite, for paths in `full_suite_paths` | 10 |

Use `full_suite_paths` for code your safety plan says must always get full
regression scope. Keep the nightly full suite as the backstop for whatever the
prediction misses.

## Comparing alternatives

When a change scores high on a task with little headroom, the agent should not
go straight to the rig:

1. Write 2–3 alternatives.
2. Score each with `score_change`, plus microbenchmarks, simulator cycles and compiler reports.
3. Drop any that fail tests or change outputs.
4. Submit only the best one or two to HIL.

Record the comparison so reviewers see why the chosen option won:

```json
{"kind": "alternative.evaluated", "payload": {"task": "brake_10ms", "chosen": "C", "candidates": [
  {"id": "A", "summary": "vector + mutex per cycle", "predicted_score": 0.75, "passed_tests": true,
   "rejected_reason": "allocation and lock in the 10 ms path"},
  {"id": "C", "summary": "ring buffer, reserved at init", "predicted_score": 0.56, "passed_tests": true}]}}
```

## Measuring and deciding

Each metric is compared candidate vs main with a seeded bootstrap 95%
confidence interval of the relative change of the mean (absolute change when
main is zero):

- **regressed:** the whole interval is worse than the threshold (default 3%, per metric in `metric_thresholds`)
- **ok:** the whole interval is within the threshold
- **inconclusive:** the interval straddles the threshold; `next_step` says whether to keep repeating

Absolute budgets are checked too. Peaks, stack and deadline misses use the
worst run; other metrics use the mean. Metrics in `higher_is_better` (fps,
throughput) are compared the other way round.

## Rules

| Rule | Checks | Severity |
|---|---|---|
| PERF-001 | The plan requires HIL and a run on the target exists after the last edit (missing, stale or none valid); low tier is noted as info | blocker |
| PERF-002 | A metric regressed beyond its threshold, a budget is broken, or outputs differ from the golden reference; an inconclusive comparison is a warning | blocker |
| PERF-003 | HIL evidence came from non-target hardware or a different build (rejected); an unrecorded build id is a warning | blocker |
| PERF-004 | The agent edited protected files: budgets, scenario lists, benchmark configs | blocker |
| PERF-005 | High predicted impact on a task with little headroom, and no alternatives were evaluated | warning |
| PERF-006 | HIL runs skipped an affected task's scenarios (blocker); skipped smoke scenarios, ran fewer repetitions than planned, or reduced scope without a `hil.plan` rationale (warning) | blocker / warning |
| PERF-007 | HIL measured a regression the predictor rated low (a "surprise"), fed into calibration | warning |

## Calibration

Every decisive measurement is an outcome for the predictor: which patterns
were flagged on the task and whether it regressed.
`--update-calibration` keeps counts per pattern. A pattern's weight is scaled
by its observed precision against a prior of 0.5, between 0.25× and 1.5×.
Regressions with no flagged pattern count as surprises. They point to
patterns or profile data the predictor is missing.

## Manifest

```json
{
  "tasks": [{"name": "brake_10ms", "paths": ["src/brake"], "scenarios": ["brake_highway", "brake_emergency"],
             "budgets": {"latency_p99_ms": 8.0, "cpu_pct": 60, "deadline_misses": 0}}],
  "smoke_scenarios": ["smoke_cruise"],
  "target_hardware": ["orin-x*"],
  "protected_paths": ["perf/*", "hil/scenarios/*"],
  "regression_threshold": 0.03,
  "metric_thresholds": {"deadline_misses": 0},
  "tiers": {"medium": 0.3, "high": 0.6},
  "repetitions": {"medium": 5, "high": 10},
  "low_headroom": 0.2,
  "hot_share": 0.2,
  "full_suite_paths": []
}
```

Task `paths`, `protected_paths` and `full_suite_paths` are normalised like edit
paths before matching, so `./src/brake`, `/src/brake` and `src\brake` all mean
`src/brake`. A pattern without a wildcard also matches everything under it.

The baseline profile is the last measurement of main on the target:

```json
{"build": "main@4f2c1d0", "rig": "orin-x-rig-02", "tasks": {
  "brake_10ms": {"metrics": {"latency_p99_ms": 7.0}, "functions": {"compute_torque": 0.31}}}}
```

## Events

| Event | Payload |
|---|---|
| `file.edit` / edit tool calls | code changes; optional `functions` |
| `build.metrics` | `{metrics: {name: {baseline, candidate}}, task?}` |
| `build.completed` or `vcs.commit` | `{build}` or `{sha}`: the build that was measured |
| `alternative.evaluated` | see above |
| `hil.plan` | the plan used: `{tier, scenarios, repetitions, rationale}` |
| `hil.result` | see [HIL_RUNNER_MCP.md](HIL_RUNNER_MCP.md) |

## Limitations

- Pattern detection is regex-based and language-light (C/C++, CUDA, Python). It predicts; it does not measure.
- Hotness and headroom are only as current as the baseline profile. Refresh it from the nightly run.
- Reduced HIL scope trades rig time for risk. Keep the nightly full suite, and follow the safety plan for ASIL code.
- Confidence intervals assume runs are independent and conditions controlled. The HIL runner must alternate baseline and candidate on the same rig.
