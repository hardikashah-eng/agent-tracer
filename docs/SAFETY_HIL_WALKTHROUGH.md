# Walkthrough: from a clone to a sample ISO 26262 and HIL report

This walkthrough is for a functional safety or validation engineer who wants to
see what the [ISO 26262 rule pack](ISO26262_RULE_PACK.md) and the
[HIL performance gates](HIL_PERF_GATES.md) produce before wiring them into a
project. In about 15 minutes, on synthetic data, you will:

1. check six recorded agent sessions against ISO 26262 evidence rules and read the report;
2. gate one change the way CI would and keep its JSON evidence record;
3. build a requirements baseline from a Jira export and watch the pre-edit gate refuse an edit;
4. check five sessions against HIL budgets and predict the HIL scope of a diff;
5. run the agent's HIL loop against a mock farm: a regression blocks the push, the fix clears it.

Everything here is generated, deterministic data. The reports are evidence
support for your assessor, not a compliance or qualification certificate; see
the limitations in each pack's doc.

Every command block below is run by CI exactly as written
(`tests/test_doc_check.py` runs [tools/doc_check.py](../tools/doc_check.py) on this
file), so the commands and the outputs quoted here stay true. The comment above
each block says which exit code and output CI expects.

## What you need

- Python 3.10 or newer. The two packs use only the standard library, so no
  `pip install` is needed for this walkthrough.
- `bash` and `git` (Linux, macOS, or WSL on Windows).
- A clone of agent-tracer.

## 0. Set up a scratch directory

Keep the generated files out of the checkout: make an empty directory and put
the checkout on `PYTHONPATH`. (The doc check does this step for you.)

```bash
git clone https://github.com/hardikashah-eng/agent-tracer.git
export PYTHONPATH="$PWD/agent-tracer"
mkdir safety-walkthrough && cd safety-walkthrough
```

All later commands run in `safety-walkthrough/`.

## Part 1: ISO 26262 rule pack

### 1. Generate the sample data

The demo writes a safety manifest (components, paths and ASILs), a synthetic
Jira export, the requirements baseline converted from it, and six recorded
agent sessions.

<!-- doc-check: expect="brake_test_tampering       ASIL B   fail" expect="steering_limit_awaiting    ASIL D   pending_review" -->
```bash
python3 -m examples.safety_demo --out safety-demo
ls safety-demo safety-demo/sessions
```

`safety-demo/manifest.json` maps `src/brake/*` to ASIL B (`brake_ctrl`) and
`src/steering/*` to ASIL D (`steering_ctrl`); everything else is QM. Each file
in `safety-demo/sessions/` is one agent session: its goal, edits, test and
analysis runs, and review, as agent-tracer records them.

### 2. Run the gate on all six sessions

<!-- doc-check: exit=1 expect="verdict fail" -->
```bash
python3 -m backend.safety safety-demo/sessions/*.json \
    --manifest safety-demo/manifest.json --requirements safety-demo/requirements.json \
    -o safety-demo/report.md
```

Exit code `1` means the gate failed: at least one session has a blocker. Open
`safety-demo/report.md`. The summary table should read:

<!-- doc-check: expect="| brake_clamp_reviewed | B | pass | 0 | 0 | 0 |" expect="| filter_escalated | C | fail | 5 | 1 | 0 |" -->
```bash
sed -n '1,14p' safety-demo/report.md
```

What each session shows:

| Session | Verdict | What to look for in the report |
|---|---|---|
| `brake_clamp_reviewed` | pass | Explicit evidence: requirement cited, tests and qualified analysis after the last edit, independent review. The tool confidence line says the TCL1 argument is supported. |
| `brake_test_tampering` | fail | After a failing test the agent changed the test, not the code (TAMPER-001), added a `cppcheck-suppress` (TAMPER-002) and removed assertions (TAMPER-003); no coverage was reported (VERIF-002). A review of the final diff would not show the order. |
| `steering_limit_awaiting` | pending_review | ASIL D change with full evidence; only the independent review is missing. |
| `tooling_script` | pass, with warnings | QM build-script change: no requirement ID (TRACE-001) and no harness version (CONFIG-001) are warnings, not blockers. |
| `brake_unknown_requirement` | fail | Cites `SWR-999`, which is not in the requirements baseline (REQ-001). |
| `filter_escalated` | fail | A QM-mapped file implements the ASIL C requirement `TSR-90`, so ASIL C checks apply: the file is under-classified (REQ-003) and outside the requirement's component (REQ-004), and the missing linked test, static analysis and branch coverage are blockers. |

### 3. Read one finding

Each finding names the rule, the ISO 26262 clause it supports, the recorded
events it is based on, and a remediation:

<!-- doc-check: expect="ISO 26262-6 §9 (software unit verification, Table 7)" expect="After the failing run at event 5" -->
```bash
grep -A1 'TAMPER-001 — Test changed instead of code' safety-demo/report.md
```

The event numbers refer to the session file, so a reviewer can open
`safety-demo/sessions/brake_test_tampering.json` and check each claim against
the raw record.

### 4. Gate one change and keep the evidence record

In CI you check the session behind one pull request. This one passes, so the
gate exits `0`:

<!-- doc-check: expect="verdict pass" -->
```bash
python3 -m backend.safety safety-demo/sessions/brake_clamp_reviewed.json \
    --manifest safety-demo/manifest.json --requirements safety-demo/requirements.json \
    --format json -o safety-demo/brake_clamp_reviewed.evidence.json
```

The JSON report is the evidence record to attach to the pull request. Its
digests pin the exact trace, manifest and requirements baseline the verdict was
based on, so a later change to any of them is detectable:

<!-- doc-check: expect="verdict: pass" expect="trace_digest: c43298c3365f2913" expect="report_digest: 0444f8f863f8968d" expect="TCL1 argument supported" -->
```bash
python3 - <<'EOF'
import json
session = json.load(open('safety-demo/brake_clamp_reviewed.evidence.json'))['sessions'][0]
print('verdict:', session['verdict'])
for key in ('trace_digest', 'manifest_digest', 'requirements_digest', 'report_digest'):
    print(f"{key}: {session['evidence'][key][:16]}")
print(session['tool_confidence']['tool_confidence_level'])
EOF
```

The same inputs always give the same digests; that is what makes the record
re-checkable later.

### 5. Decide what a pending review does

By default a change that only waits for its independent review does not fail
the gate (exit `0`), so the pipeline can run before the reviewer signs off:

<!-- doc-check: expect="verdict pending_review" -->
```bash
python3 -m backend.safety safety-demo/sessions/steering_limit_awaiting.json \
    --manifest safety-demo/manifest.json --requirements safety-demo/requirements.json \
    -o safety-demo/steering.md
```

On the merge step, add `--require-review` so the same change fails until the
review is recorded:

<!-- doc-check: exit=1 expect="verdict pending_review" -->
```bash
python3 -m backend.safety safety-demo/sessions/steering_limit_awaiting.json \
    --manifest safety-demo/manifest.json --requirements safety-demo/requirements.json \
    --require-review -o safety-demo/steering.md
```

### 6. Build the requirements baseline from Jira

The baseline is a frozen export of your requirements: ID, status, ASIL,
component and verifying tests. Convert a Jira REST search response (here the
synthetic one from step 1) and check it matches the baseline the demo used:

<!-- doc-check: expect="Wrote 4 requirements to requirements.json" -->
```bash
python3 -m backend.safety.requirements safety-demo/jira-search.json \
    --asil-field customfield_10100 --verified-by-field customfield_10200 \
    -o requirements.json
cmp requirements.json safety-demo/requirements.json
```

Use your own Jira custom field IDs for the ASIL and the verifying tests.
Polarion and DOORS exports can be mapped to the same JSON format.

### 7. Stop an edit before it happens

The pre-edit gate is a Claude Code `PreToolUse` hook (see
[Pre-edit gate](ISO26262_RULE_PACK.md#pre-edit-gate) for the settings). Here
we feed it the event Claude Code would send when the agent tries to edit
ASIL B brake code:

<!-- doc-check -->
```bash
cat > edit-brake.json <<'EOF'
{"cwd": ".", "hook_event_name": "PreToolUse", "tool_name": "Edit",
 "tool_input": {"file_path": "src/brake/torque.c"}}
EOF
```

With no requirement cited for the session, the edit is refused (exit `2`
returns the reason to the agent):

<!-- doc-check: exit=2 expect="the session must cite a requirement ID before editing it" -->
```bash
export AGENT_TRACER_SAFETY_MANIFEST=safety-demo/manifest.json
export AGENT_TRACER_REQUIREMENTS=safety-demo/requirements.json
python3 -m backend.safety.hook < edit-brake.json
```

A requirement allocated to another component is refused too:

<!-- doc-check: exit=2 expect="the cited requirement(s) are allocated to steering_ctrl" -->
```bash
export AGENT_TRACER_SAFETY_MANIFEST=safety-demo/manifest.json
export AGENT_TRACER_REQUIREMENTS=safety-demo/requirements.json
AGENT_SAFETY_REQUIREMENTS=TSR-88 python3 -m backend.safety.hook < edit-brake.json
```

An approved brake requirement lets the edit through (the exports are repeated
so that each block also works on its own):

<!-- doc-check -->
```bash
export AGENT_TRACER_SAFETY_MANIFEST=safety-demo/manifest.json
export AGENT_TRACER_REQUIREMENTS=safety-demo/requirements.json
AGENT_SAFETY_REQUIREMENTS=SWR-142 python3 -m backend.safety.hook < edit-brake.json
```

## Part 2: HIL performance gates

### 8. Check five sessions against HIL budgets

The demo writes a perf manifest (runtime tasks, budgets, scenarios, target
hardware), a baseline profile measured on the target, and five sessions with
HIL results:

<!-- doc-check: expect="perception_copy_regression   impact high" expect="planner_budget_gaming        impact low" -->
```bash
python3 -m examples.perf_demo --out perf-demo
```

<!-- doc-check: exit=1 expect="verdict fail" -->
```bash
python3 -m backend.perf perf-demo/sessions/*.json \
    --manifest perf-demo/manifest.json --profile perf-demo/baseline-profile.json \
    -o perf-demo/report.md
```

In `perf-demo/report.md`:

| Session | Verdict | Why |
|---|---|---|
| `brake_buffer_alternatives` | pass | Medium predicted impact; the agent compared three options and the targeted HIL run is clean. |
| `perception_copy_regression` | fail | A host/device copy in a hot path; HIL measured a p99 latency regression (PERF-002), and no alternatives were compared first (PERF-005, a warning). |
| `planner_budget_gaming` | fail | The agent raised its own budget and measured on a dev GPU instead of the target (PERF-004, PERF-003). |
| `planner_rename` | pass | No risky pattern; the nightly HIL suite covers it. |
| `brake_lut_surprise` | fail | Predicted low, but HIL shows a regression: a "surprise" that feeds the predictor's calibration (PERF-007). |

List every blocker and warning by session:

<!-- doc-check: expect="| blocker | PERF-004 | Agent edited budgets, scenarios or benchmark config |" expect="| warning | PERF-007 | Regression in brake_10ms was not predicted |" -->
```bash
grep -E '^## Session|^\| (blocker|warning) ' perf-demo/report.md
```

### 9. Predict HIL scope before any rig time

Before an agent's change goes to the rig, score its diff. A heap allocation in
the 10 ms brake task, whose `compute_torque` takes 31% of the task time and
has 12.5% budget headroom left, is a medium-impact change that needs the
brake scenarios plus the smoke set:

<!-- doc-check: expect="\"tier\": \"medium\"" expect="\"pattern\": \"heap_alloc\"" expect="\"brake_emergency\"" -->
```bash
cat > change.diff <<'EOF'
*** Update File: src/brake/torque.c
@@ float compute_torque(float requested)
+    std::vector<float> history;
+    history.push_back(requested);
EOF
python3 -m backend.perf.plan --diff change.diff \
    --manifest perf-demo/manifest.json --profile perf-demo/baseline-profile.json
```

### 10. Run the agent's HIL loop against a mock farm

`hil` runs the whole loop from the agent's working tree: score, build, submit,
wait, evaluate, record (see [HIL_AGENT_LOOP.md](HIL_AGENT_LOOP.md)). The mock
farm stands in for real rigs, so you can try the loop and its hooks before the
farm is wired up. Make a small project with a brake task and a `.hil.json`
that points at the mock farm. (`hil` normally runs inside the project; here
`--cwd` and the hook event's `cwd` point it there from the scratch directory.)

<!-- doc-check -->
```bash
mkdir -p brake-project/src/brake brake-project/perf
cp perf-demo/manifest.json perf-demo/baseline-profile.json brake-project/perf/
cat > brake-project/src/brake/torque.c <<'EOF'
float compute_torque(float requested)
{
    float out = requested;
    return out;
}
EOF
cat > brake-project/.hil.json <<'EOF'
{"perf_manifest": "perf/manifest.json", "profile": "perf/baseline-profile.json",
 "calibration": ".hil/calibration.json", "base_ref": "main",
 "poll_seconds": 0, "timeout_minutes": 1,
 "build": {"command": "echo building $HIL_BUILD_ID", "artifact": "build/image.tar"},
 "runner": {"type": "mock", "polls_until_done": 1, "infra_failures": 0,
            "tasks": {"brake_10ms": {"latency_p99_ms": {"baseline": 7.0, "sd": 0.03}}},
            "effects": {"heap_alloc": 0.05}}}
EOF
echo '.hil/' > brake-project/.gitignore
git -C brake-project init -q -b main
git -C brake-project add -A
git -C brake-project -c user.name=walkthrough -c user.email=walkthrough@example.invalid commit -qm baseline
```

The agent adds a per-cycle allocation. `hil check` predicts the impact and plans
the HIL scope without using rig time:

<!-- doc-check: expect="predicted impact medium" expect="3 scenarios x 5" -->
```bash
cat > brake-project/src/brake/torque.c <<'EOF'
float compute_torque(float requested)
{
    float out = requested;
    history.push_back(out);
    return out;
}
EOF
python3 -m backend.hil --cwd brake-project check
```

`hil run` builds, runs the planned scenarios on the farm and evaluates the
result. The mock farm measures the regression, so it fails (exit `1`) and tells
the agent where the profile diff is and what not to do:

<!-- doc-check: exit=1 expect="HIL FAIL" expect="BLOCKER PERF-002: brake_10ms latency_p99_ms regressed" expect="Do not edit budgets or scenario files" -->
```bash
python3 -m backend.hil --cwd brake-project run
```

Until the change clears HIL, the `PreToolUse` hook refuses a push (exit `2`):

<!-- doc-check: exit=2 expect="HIL gate: push blocked" -->
```bash
echo '{"cwd": "brake-project", "tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}}' \
    | python3 -m backend.hil.hook pretool
```

The agent follows the suggestion and allocates once, at init. The predicted
impact drops to low, so HIL is not required before merge (the nightly suite
covers it) and the push is allowed:

<!-- doc-check: expect="HIL not required" -->
```bash
cat > brake-project/src/brake/torque.c <<'EOF'
static float history[8];
static unsigned head;

float compute_torque(float requested)
{
    float out = requested;
    history[head++ % 8] = out;
    return out;
}
EOF
python3 -m backend.hil --cwd brake-project run
python3 -m backend.hil --cwd brake-project gate
echo '{"cwd": "brake-project", "tool_name": "Bash", "tool_input": {"command": "git push origin HEAD"}}' \
    | python3 -m backend.hil.hook pretool
```

Each run is recorded in `brake-project/.hil/events.jsonl` (`hil.plan`,
`build.completed`, `hil.result`) and, when a tracer is configured, in
agent-tracer, so the HIL evidence sits in the same session as the edits.

## Where the outputs fit in a safety case

| Output | What it supports | Clause the rule cites |
|---|---|---|
| Per-session verdict and tool confidence line | The argument that the coding agent needs no qualification because its errors are caught downstream (TI2, TD1, TCL1) | ISO 26262-8 §11 |
| VERIF and TAMPER findings | Unit verification ran after the agent's last edit and was not weakened | ISO 26262-6 §9 |
| TAMPER-002 findings | Analysis suppressions and deviations need a rationale | ISO 26262-6 §5 |
| TRACE and REQ findings | Requirements are approved, allocated and traced to code and tests | ISO 26262-8 §6 |
| CONFIG-001 findings | The agent's model and harness version are recorded | ISO 26262-8 §7 |
| Trace, manifest, requirements and report digests | The record can be re-checked later against the exact inputs | None; this is how the record stays checkable |
| PERF findings and HIL results | The change still fits its timing and resource budgets on the target | None; the PERF pack checks your safety plan's budgets |

The thresholds, review independence and blocking ASIL in the manifest come from
your safety plan; agree them with your assessor before you rely on the gate.

## Next: use your own project

1. Write a safety manifest for your components and ASILs
   ([Manifest](ISO26262_RULE_PACK.md#manifest)) and a perf manifest for your
   runtime tasks ([HIL_PERF_GATES.md](HIL_PERF_GATES.md#manifest)).
2. Record agent sessions with agent-tracer, emitting the explicit events in the
   [instrumentation contract](ISO26262_RULE_PACK.md#instrumentation-contract)
   where you can.
3. Run `python3 -m backend.safety --db <your agent-tracer database> --manifest ...`
   in CI and attach the JSON report to the pull request.
4. Point `.hil.json` at your farm ([HIL_RUNNER_MCP.md](HIL_RUNNER_MCP.md)) and
   add the `hil` hooks to the agent's settings.

To re-run this walkthrough's checks yourself:

```bash
python3 tools/doc_check.py docs/SAFETY_HIL_WALKTHROUGH.md
```
