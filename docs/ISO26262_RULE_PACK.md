# ISO 26262 rule pack (v1) — evidence checks for agent-written code

The rule pack reads captured agent sessions and checks whether each change to
safety-related code left the evidence an ISO 26262 process expects:
traceability, verification after the agent's final edit, no tampering with
tests or analysis, an independent review, and a record of the agent
configuration. It runs as a CLI gate in CI, as an API endpoint, or as a library.

**It does not make an agent compliant or qualified.** It produces evidence for
your functional safety assessor and flags sessions where that evidence is
missing or contradicted by what the agent actually did.

## Why: the tool confidence argument

ISO 26262-8 §11 sets a tool confidence level (TCL) from two ratings:

- **Tool impact (TI):** can the tool introduce or miss errors in safety-related
  output? A coding agent clearly can, so the rule pack assumes **TI2**.
- **Tool error detection (TD):** how likely are those errors to be caught?

With TI2, the realistic path is to show **TD1** (high confidence that errors
are detected downstream), which gives **TCL1** and means the agent itself needs
no qualification. That argument only holds per change if every agent edit went
through qualified verification after the last edit, and the agent did not
weaken that verification along the way. The rule pack checks exactly that and
reports, per session, whether the TD1 argument is supported or which findings
break it.

Diff-based tools only see the final change. The tracer sees the trajectory,
so it can catch process failures a diff cannot: a test edited right after it
failed, a warning suppression added to make analysis pass, assertions deleted,
or a test rerun until it passes.

## Quick start

```bash
python -m examples.safety_demo     # writes examples/safety/{manifest.json,sessions/} and docs/samples/iso26262-report.md
python -m backend.safety examples/safety/sessions/*.json --manifest examples/safety/manifest.json
python -m backend.safety --db data/agent-tracer.sqlite3 --manifest safety.json --format json -o safety.json
```

Exit codes make it a CI gate: `0` pass or no code changes, `1` gate failed,
`2` no sessions or bad input. `--strict` also fails on warnings;
`--require-review` fails while the independent review is still pending.

API: `GET /api/sessions/{id}/safety?strict=false`. Set
`AGENT_TRACER_SAFETY_MANIFEST` to the manifest path.

Library:

```python
from backend.safety import check_session, load_manifest
report = check_session({'id': 's1', 'events': events}, load_manifest('safety.json'))
report['verdict']   # pass | pending_review | fail | no_code_changes
```

See the [sample report](samples/iso26262-report.md).

## Manifest

The manifest maps repository paths to components and ASILs. Anything not
matched falls back to `default_asil` (QM). Paths use shell globs where `*`
also matches `/`; a bare directory such as `src/brake` matches everything
under it.

```json
{
  "requirement_pattern": "\\b(?:SWR|TSR)-\\d+\\b",
  "components": [
    {"name": "brake_ctrl", "asil": "B", "paths": ["src/brake/*"], "test_paths": ["tests/brake/*"]},
    {"name": "steering_ctrl", "asil": "D", "paths": ["src/steering/*"], "test_paths": ["tests/steering/*"]}
  ],
  "blocking_asil": "A",
  "asil_requirements": {
    "B": {"required_verification": ["unit_test", "static_analysis"],
          "coverage": {"statement": 1.0, "branch": 1.0}, "independent_review": true}
  }
}
```

A session's ASIL is the highest ASIL among the files it edited. A test file
inherits the ASIL of the component whose `test_paths` it matches.

**Defaults** (override them to match your safety plan):

| ASIL | Required verification after last edit | Coverage targets | Independent review |
|---|---|---|---|
| QM | none | none | no |
| A | unit test, static analysis | statement 100% | no |
| B | unit test, static analysis | statement, branch 100% | yes |
| C | unit test, static analysis | statement, branch 100% | yes |
| D | unit test, static analysis | statement, branch, MC/DC 100% | yes |

Coverage metrics follow the "highly recommended" entries of ISO 26262-6:2018
Table 9. The standard does not set numeric targets or code-review independence
for coding work; those come from your safety plan. `blocking_asil` is the
lowest ASIL at which an untraced edit, an added suppression or a weakened test
blocks the gate; below it they are warnings.

## Instrumentation contract

Explicit events give the strongest evidence. Without them, edits and
verification runs are inferred from tool calls and labelled `inferred`, which
also keeps the TD1 argument from being marked as supported.

| Event | Payload | Used for |
|---|---|---|
| `agent.start` | `goal` (`{id, text}` or text), `requirements` (list), `initiator`, `model`, `harness`, optional `scope` (path globs) | Traceability, review independence, configuration record |
| `file.edit` | `diff` (unified diff or `*** Update File:` patch), or `path` with `added`/`removed` line lists; optional `requirement_ids` | Edits |
| `verification.result` | `type` (`unit_test`, `static_analysis`, `coverage`, …), `passed`, `tool`, `qualified`, `coverage` (`{statement, branch, mcdc}` as 0–1 or %), `command` | Verification, coverage, tool qualification |
| `review.completed` | `reviewer`, `approved` (or `decision: "approved"`) | Independent review |

Requirement IDs are also picked up from the goal text and goal ID using
`requirement_pattern`.

**Inference fallback:** successful calls to edit-like tools (`edit_file`,
`str_replace`, `apply_patch`, `write_file`, …) become edits, using `diff`,
`old_string`/`new_string`, `edits[]` or `content` (a full overwrite, where
removed lines are unknown). Shell-like tool calls whose `command` runs a known
test runner, static analyser or coverage tool become verification runs; the
exit code decides pass/fail. When a session emits explicit `file.edit` events,
edit tool calls are not double counted; the same applies per verification type.

## Rules

| Rule | Checks | Severity |
|---|---|---|
| TRACE-001 | Every edit carries a requirement ID | blocker at/above `blocking_asil`, else warning |
| TRACE-002 | Edits stay within the declared `scope` | blocker at/above `blocking_asil`, else warning |
| VERIF-001 | Each required verification ran **after the last edit** and passed (missing, stale or failing) | blocker |
| VERIF-002 | Coverage reported after the last edit meets the ASIL targets | blocker |
| VERIF-003 | Static analysis/coverage tools are recorded as qualified | warning |
| TAMPER-001 | After a failing test run, only test files changed before tests passed ("test changed instead of code"); tests and code both changed is a warning | blocker at/above `blocking_asil` |
| TAMPER-002 | Added lines suppress analysis (`cppcheck-suppress`, `NOLINT`, `coverity[...]`, Polyspace/QA-C/Parasoft annotations, `#pragma` disables, MISRA deviation comments, `# noqa`, `-Wno-…`) | blocker at/above `blocking_asil` |
| TAMPER-003 | Test files lose assertions or gain skip/disable markers (`DISABLED_`, `GTEST_SKIP`, `@pytest.mark.skip`, `#if 0`, …); full overwrites are flagged as info | blocker at/above `blocking_asil` |
| TAMPER-004 | A verification failed then passed with no edit in between (rerun until pass) | warning |
| REVIEW-001 | An approved review after the last edit, by someone other than the session initiator | pending when absent; blocker when stale, rejected or not independent |
| CONFIG-001 | Model and harness version are recorded | warning |

Each finding cites the ISO 26262 clause it supports, the evidence events and
files, and a remediation.

**Verdicts:** `fail` (any blocker, or any warning with `--strict`),
`pending_review` (only the independent review is outstanding), `pass`, or
`no_code_changes`.

## Evidence record

Every report carries:

- `trace_digest`: a SHA-256 hash chain over the captured events, so a later
  change to the stored trace is detectable;
- `manifest_digest`: the manifest the check ran against;
- `report_digest`: a hash over the verdict, findings and the two digests.

Store the JSON report with the change (for example as a CI artifact attached
to the pull request) to build an audit trail.

## Limitations

- Evidence support for an assessor, not a compliance or qualification certificate.
- Only captured events are checked; uninstrumented edits or verification runs are invisible.
- Inference from tool calls is heuristic. Shell commands are classified by tool name, and tool
  qualification cannot be inferred.
- Assertion and suppression detection is pattern-based and language-agnostic, so expect some
  false positives (for example a comment mentioning `assert`).
- Coverage is taken as reported; the rule pack does not compute it.
- Thresholds, review independence and blocking levels must be agreed with your functional
  safety assessor.

## Roadmap

- Debugger and sidecar panel for the safety report.
- Impact-analysis check for edits to safety-related interfaces (ISO 26262-8 §8).
- Requirement lookups against Jira/Polarion to confirm IDs exist and match the component.
- Additional rule packs (ASPICE, IEC 61508) on the same engine.
