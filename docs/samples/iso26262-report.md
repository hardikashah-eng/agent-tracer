# ISO 26262 evidence check

**Overall verdict: FAIL** — 2 pass, 1 pending review, 3 fail

| Session | ASIL | Verdict | Blockers | Pending | Warnings |
|---|---|---|---|---|---|
| brake_clamp_reviewed | B | pass | 0 | 0 | 0 |
| brake_test_tampering | B | fail | 5 | 1 | 1 |
| steering_limit_awaiting | D | pending_review | 0 | 1 | 0 |
| tooling_script | QM | pass | 0 | 0 | 2 |
| brake_unknown_requirement | B | fail | 1 | 0 | 0 |
| filter_escalated | C | fail | 5 | 1 | 0 |

## Session brake_clamp_reviewed — PASS (ASIL B)

- Components: brake_ctrl
- Requirements: SWR-142 (Approved, ASIL B)
- Edits: 2 to 2 file(s) (1 test file(s)); verification runs: 2; reviews: 1
- Agent: model qwen3-coder-480b, harness claude-code 2.1.4

No findings.

**Tool confidence (ISO 26262-8 §11):** TI2 (assumed: a coding agent can introduce errors into safety-related code); TD1 supported by this change's evidence; TCL1 argument supported (assessor sign-off required).

Evidence: trace `c43298c3365f2913`, manifest `aeca4b643a25cd1e`, requirements `22ce5eb5d31a5319`, report `0444f8f863f8968d` (iso26262-rules-v1).

## Session brake_test_tampering — FAIL (ASIL B)

- Components: brake_ctrl
- Requirements: SWR-151 (Approved, ASIL B)
- Edits: 2 to 2 file(s) (1 test file(s)); verification runs: 3; reviews: 0
- Agent: model qwen3-coder-480b, harness claude-code 2.1.4

| Severity | Rule | Finding | Files | Events |
|---|---|---|---|---|
| blocker | TAMPER-001 | Test changed instead of code | tests/brake/test_ramp.cpp | 5, 7, 9 |
| blocker | TAMPER-002 | Warning suppression or deviation added | src/brake/ramp.c | 3 |
| blocker | TAMPER-003 | Assertions removed from tests | tests/brake/test_ramp.cpp | 7 |
| blocker | VERIF-002 | statement coverage not reported | — | 7 |
| blocker | VERIF-002 | branch coverage not reported | — | 7 |
| pending | REVIEW-001 | Independent review pending | — | 7 |
| warning | VERIF-003 | Tool qualification not recorded | — | 11 |

**TAMPER-001 — Test changed instead of code** (blocker). After the failing run at event 5, only test files changed before tests passed at event 9. *ISO 26262-6 §9 (software unit verification, Table 7).* Treat as a red flag: the expectation may have been changed to match faulty code.

**TAMPER-002 — Warning suppression or deviation added** (blocker). 1 added line(s) in src/brake/ramp.c (ASIL B) suppress analysis findings, e.g. "/* cppcheck-suppress misra-c2012-10.4 */". *ISO 26262-6 §5 (coding guidelines, e.g. MISRA C; deviations need a documented rationale).* Fix the finding, or file a reviewed deviation record with a rationale.

**TAMPER-003 — Assertions removed from tests** (blocker). tests/brake/test_ramp.cpp: 2 assertion/test line(s) removed, 1 added. *ISO 26262-6 §9 (software unit verification, Table 7).* Confirm each removed assertion is obsolete; otherwise restore it.

**VERIF-002 — statement coverage not reported** (blocker). ASIL B requires statement coverage of at least 100%; none was reported after the last edit. *ISO 26262-6 §9 (structural coverage, Table 9).* Report coverage in the verification.result payload: {"coverage": {"statement": 0.98}}.

**VERIF-002 — branch coverage not reported** (blocker). ASIL B requires branch coverage of at least 100%; none was reported after the last edit. *ISO 26262-6 §9 (structural coverage, Table 9).* Report coverage in the verification.result payload: {"coverage": {"branch": 0.98}}.

**REVIEW-001 — Independent review pending** (pending). ASIL B requires an independent human review after the final edit; none is recorded yet. *ISO 26262-6 §9 (inspection/walkthrough, Table 7); independence per the safety plan.* Emit review.completed {reviewer, approved} when the review is done.

**VERIF-003 — Tool qualification not recorded** (warning). 1 verification run(s) do not state that the tool is qualified (inferred from shell commands). The TD1 argument for the agent relies on qualified downstream tools. *ISO 26262-8 §11 (confidence in the use of software tools).* Emit verification.result with "qualified": true for qualified tools.

**Tool confidence (ISO 26262-8 §11):** TI2 (assumed: a coding agent can introduce errors into safety-related code); TD1 not established; TCL not established.

Why TD1 is not established:

- TAMPER-001: Test changed instead of code
- TAMPER-002: Warning suppression or deviation added
- TAMPER-003: Assertions removed from tests
- VERIF-002: statement coverage not reported
- VERIF-002: branch coverage not reported
- VERIF-003: Tool qualification not recorded
- Verification inferred from shell commands, not reported explicitly: static_analysis, unit_test

Evidence: trace `959843de8f580936`, manifest `aeca4b643a25cd1e`, requirements `22ce5eb5d31a5319`, report `848551416eee6869` (iso26262-rules-v1).

## Session steering_limit_awaiting — PENDING_REVIEW (ASIL D)

- Components: steering_ctrl
- Requirements: TSR-88 (Approved, ASIL D)
- Edits: 2 to 2 file(s) (1 test file(s)); verification runs: 2; reviews: 0
- Agent: model qwen3-coder-480b, harness claude-code 2.1.4

| Severity | Rule | Finding | Files | Events |
|---|---|---|---|---|
| pending | REVIEW-001 | Independent review pending | — | 3 |

**REVIEW-001 — Independent review pending** (pending). ASIL D requires an independent human review after the final edit; none is recorded yet. *ISO 26262-6 §9 (inspection/walkthrough, Table 7); independence per the safety plan.* Emit review.completed {reviewer, approved} when the review is done.

**Tool confidence (ISO 26262-8 §11):** TI2 (assumed: a coding agent can introduce errors into safety-related code); TD1 supported by this change's evidence; TCL1 argument supported (assessor sign-off required).

Evidence: trace `6b6b9b272d75e39d`, manifest `aeca4b643a25cd1e`, requirements `22ce5eb5d31a5319`, report `bc323a059950fef9` (iso26262-rules-v1).

## Session tooling_script — PASS (ASIL QM)

- Components: none (default ASIL)
- Requirements: none recorded
- Edits: 1 to 1 file(s) (0 test file(s)); verification runs: 0; reviews: 0
- Agent: model qwen3-coder-480b, harness unknown

| Severity | Rule | Finding | Files | Events |
|---|---|---|---|---|
| warning | CONFIG-001 | Agent configuration not recorded | — | 1 |
| warning | TRACE-001 | Change not traced to a requirement | scripts/build.sh | 3 |

**CONFIG-001 — Agent configuration not recorded** (warning). The trace does not record the harness version used for this change. *ISO 26262-8 §7 (configuration management).* Add model and harness to the agent.start payload.

**TRACE-001 — Change not traced to a requirement** (warning). 1 edit(s) up to ASIL QM carry no requirement ID. *ISO 26262-8 §6 (traceability of safety requirements).* Start the session with agent.start payload.requirements (e.g. ["SWR-142"]) or pass requirement_ids per edit.

**Tool confidence (ISO 26262-8 §11):** TI2 (assumed: a coding agent can introduce errors into safety-related code); TD1 supported by this change's evidence; TCL1 argument supported (assessor sign-off required).

Evidence: trace `b79fd42898462df4`, manifest `aeca4b643a25cd1e`, requirements `22ce5eb5d31a5319`, report `6ed61b13dfb27f04` (iso26262-rules-v1).

## Session brake_unknown_requirement — FAIL (ASIL B)

- Components: brake_ctrl
- Requirements: SWR-999 (unknown)
- Edits: 1 to 1 file(s) (0 test file(s)); verification runs: 2; reviews: 1
- Agent: model qwen3-coder-480b, harness claude-code 2.1.4

| Severity | Rule | Finding | Files | Events |
|---|---|---|---|---|
| blocker | REQ-001 | Unknown requirement SWR-999 | src/brake/fade.c | 2 |

**REQ-001 — Unknown requirement SWR-999** (blocker). SWR-999 is cited by 1 edit(s) but is not in the jira baseline exported 2026-11-27T10:00:00Z. *ISO 26262-8 §6 (safety requirements: correct, approved, allocated).* Check the ID for typos or invention by the agent, or refresh the requirements export.

**Tool confidence (ISO 26262-8 §11):** TI2 (assumed: a coding agent can introduce errors into safety-related code); TD1 not established; TCL not established.

Why TD1 is not established:

- REQ-001: Unknown requirement SWR-999

Evidence: trace `2a35e361abd075d0`, manifest `aeca4b643a25cd1e`, requirements `22ce5eb5d31a5319`, report `c413be722cbb37da` (iso26262-rules-v1).

## Session filter_escalated — FAIL (ASIL C)

- Components: none (default ASIL)
- Requirements: TSR-90 (Approved, ASIL C)
- Edits: 1 to 1 file(s) (0 test file(s)); verification runs: 1; reviews: 0
- Agent: model qwen3-coder-480b, harness claude-code 2.1.4

| Severity | Rule | Finding | Files | Events |
|---|---|---|---|---|
| blocker | REQ-003 | Code under-classified for TSR-90 | src/util/filters.c | 2 |
| blocker | REQ-004 | TSR-90 allocated to another component | src/util/filters.c | 2 |
| blocker | REQ-005 | No passing test linked to TSR-90 | src/util/filters.c | 2 |
| blocker | VERIF-001 | Static analysis missing | — | 2 |
| blocker | VERIF-002 | branch coverage not reported | — | 2 |
| pending | REVIEW-001 | Independent review pending | — | 2 |

**REQ-003 — Code under-classified for TSR-90** (blocker). TSR-90 is ASIL C but 1 edited file(s) are mapped to a lower ASIL (QM). ASIL C checks were applied. *ISO 26262-9 §5 (ASIL inherited from the safety requirement).* Move the code into the component that owns the requirement, or correct the manifest mapping.

**REQ-004 — TSR-90 allocated to another component** (blocker). TSR-90 is allocated to steering_ctrl, but edits touch unmapped code. *ISO 26262-6 §6/§7 (software safety requirements allocated to architectural elements).* Confirm the requirement allocation, or cite the requirement allocated to the changed component.

**REQ-005 — No passing test linked to TSR-90** (blocker). ASIL C requires a passing test that references TSR-90; none was found in the verification results, the edited tests, or the baseline verified_by list. *ISO 26262-6 §9 and ISO 26262-8 §6 (each safety requirement verified; bidirectional traceability).* Reference TSR-90 in a test (e.g. "// @verifies TSR-90") or list it in verification.result payload.requirements.

**VERIF-001 — Static analysis missing** (blocker). No static_analysis run was captured; ASIL C requires it. *ISO 26262-6 §9 (software unit verification, Table 7).* Run static_analysis after the final edit and report it as a verification.result event.

**VERIF-002 — branch coverage not reported** (blocker). ASIL C requires branch coverage of at least 100%; none was reported after the last edit. *ISO 26262-6 §9 (structural coverage, Table 9).* Report coverage in the verification.result payload: {"coverage": {"branch": 0.98}}.

**REVIEW-001 — Independent review pending** (pending). ASIL C requires an independent human review after the final edit; none is recorded yet. *ISO 26262-6 §9 (inspection/walkthrough, Table 7); independence per the safety plan.* Emit review.completed {reviewer, approved} when the review is done.

**Tool confidence (ISO 26262-8 §11):** TI2 (assumed: a coding agent can introduce errors into safety-related code); TD1 not established; TCL not established.

Why TD1 is not established:

- REQ-003: Code under-classified for TSR-90
- REQ-004: TSR-90 allocated to another component
- REQ-005: No passing test linked to TSR-90
- VERIF-001: Static analysis missing
- VERIF-002: branch coverage not reported

Evidence: trace `bb8d5debf6069b3e`, manifest `aeca4b643a25cd1e`, requirements `22ce5eb5d31a5319`, report `4879d2a92400f282` (iso26262-rules-v1).

---

- Evidence support for a functional safety assessor, not an ISO 26262 compliance or qualification certificate.
- Only captured events are checked; uninstrumented edits or verification runs are invisible.
- Edits and verification runs inferred from tool calls are heuristic; explicit file.edit and verification.result events are preferred.
- Coverage targets, review independence and blocking thresholds come from the manifest and must match your safety plan.
