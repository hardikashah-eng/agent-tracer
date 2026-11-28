---
name: hil-loop
description: Run hardware-in-the-loop (HIL) performance checks for code changes to runtime tasks on target hardware. Use after finishing a change to real-time, perception, control or GPU code, when a HIL gate blocks finishing or pushing, or when asked whether a change regresses latency, CPU, memory or GPU on the target.
---

# HIL loop

Changes to code that runs on the target ECU/SoC must prove they don't regress
latency, CPU, memory or GPU. The `hil` tool decides whether a change needs a
HIL run, builds it, runs it on a rig and evaluates the result. You only call it.

Use the MCP tools (`hil_check`, `hil_suggest`, `hil_run`, `hil_wait`, `hil_status`, `hil_gate`)
when they are available, or the CLI: `python -m backend.hil <command>` (with
agent-tracer on `PYTHONPATH`).

## When to run it

- **While choosing an approach:** run `hil check` on each candidate. It uses no
  rig time. If it reports medium or high impact, run `hil suggest`: it ranks
  remedies with a predicted score, trade-off and how to prove each is safe.
  Turn the top 2–3 into alternatives and keep the one with the lowest predicted
  impact that passes tests and keeps outputs identical. Record the comparison
  as an `alternative.evaluated` event when your harness supports it.
- **Once the change is complete:** run `hil run` once, not after every edit.
  Each run spends rig budget.
- **When a hook says "HIL gate":** do what it says. Don't work around it.

## Running it

1. `hil run --background` (MCP: `hil_run`, background by default). It returns
   "not required", a cached result, or a job id.
2. Keep working while it runs: tests, docs, review.
3. `hil wait` (or `hil status`) to collect the result.

## Reading the result

- **PASS:** you're cleared. Mention the result in your summary or PR.
- **FAIL:**
  1. Read the regressed metrics and `.hil/jobs/<job>/profile.txt`. The top
     movers tell you which function got slower.
  2. Run `hil suggest`. Remedies for flags inside the slow functions are listed
     first. `hil suggest --llm` adds patches that applied, scored lower and
     passed the project's build and tests; review before applying them.
  3. Apply a remedy, record it with `hil suggest --applied <remedy-id>`, then
     `hil check` and `hil run` again.
- **Pending, cancelled or rig failure:** the change is not cleared. A rig
  failure is not a verdict on your code; say so and leave the change uncleared.
  Don't claim it passed.
- **Budget used up:** batch remaining changes or ask a person. Don't loop on reruns.

## Never

- Edit budgets, scenario lists, benchmark configs or the perf manifest. These
  are protected and the gate blocks it.
- Make code faster by skipping work, dropping frames, disabling features or
  changing outputs. Outputs must match the golden reference.
- Measure on dev hardware and present it as target evidence.
- Use `--force` reruns to fish for a passing result. A flaky pass is weak
  evidence.
