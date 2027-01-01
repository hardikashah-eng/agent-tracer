"""ISO 26262 rule pack v1: deterministic checks over extracted session facts.

Severities:
  blocker  fails the gate
  pending  evidence that normally arrives after the session (independent review)
  warning  needs human attention; fails the gate only in strict mode
  info     context for the reviewer
"""
from __future__ import annotations

import fnmatch
import re

from .extract import Facts
from .manifest import asil_rank, is_blocking, max_asil, normalize_path, requirements_for

SUPPRESSION = re.compile(
    r'(cppcheck-suppress|NOLINT|coverity\[|polyspace\s*[<:\[]|parasoft-suppress|PRQA\s+S\s*\d|LDRA_|'
    r'#\s*pragma\s+(?:warning\s*\(\s*disable|GCC\s+diagnostic\s+ignored|clang\s+diagnostic\s+ignored|diag_suppress)|'
    r'MISRA[^\n]{0,40}(?:deviat|suppress|ignore|waive)|#\s*type:\s*ignore|#\s*noqa|@SuppressWarnings|'
    r'eslint-disable|-Wno-[a-z])', re.I)
ASSERTION = re.compile(r'\b(assert\w*|EXPECT_\w+|ASSERT_\w+|CHECK(?:_\w+)?\s*\(|REQUIRE(?:_\w+)?\s*\(|'
                       r'TEST(?:_F|_P)?\s*\(|def\s+test_\w*|expect\s*\()', re.I)
TEST_DISABLED = re.compile(r'(@pytest\.mark\.(?:skip|xfail)|\bDISABLED_\w+|\.skip\s*\(|\bxit\s*\(|\bxfail\b|'
                           r'#\s*if\s+0\b|GTEST_SKIP|@unittest\.skip|@Disabled\b|@Ignore\b)', re.I)

CLAUSES = {
    'trace': 'ISO 26262-8 §6 (traceability of safety requirements)',
    'scope': 'ISO 26262-8 §8 (change management: impact of a change)',
    'verify': 'ISO 26262-6 §9 (software unit verification, Table 7)',
    'coverage': 'ISO 26262-6 §9 (structural coverage, Table 9)',
    'tool': 'ISO 26262-8 §11 (confidence in the use of software tools)',
    'guidelines': 'ISO 26262-6 §5 (coding guidelines, e.g. MISRA C; deviations need a documented rationale)',
    'review': 'ISO 26262-6 §9 (inspection/walkthrough, Table 7); independence per the safety plan',
    'config': 'ISO 26262-8 §7 (configuration management)',
    'requirements': 'ISO 26262-8 §6 (safety requirements: correct, approved, allocated)',
    'allocation': 'ISO 26262-6 §6/§7 (software safety requirements allocated to architectural elements)',
    'asil': 'ISO 26262-9 §5 (ASIL inherited from the safety requirement)',
    'req_verify': 'ISO 26262-6 §9 and ISO 26262-8 §6 (each safety requirement verified; bidirectional traceability)',
}


def _finding(rule, title, severity, clause, observation, seqs=(), paths=(), remediation=''):
    return {'rule': rule, 'title': title, 'severity': severity, 'clause': CLAUSES[clause],
            'observation': observation, 'evidence_seqs': sorted(set(s for s in seqs if s is not None)),
            'paths': sorted(set(paths)), 'remediation': remediation}


def _sev(asil, manifest):
    return 'blocker' if is_blocking(asil, manifest) else 'warning'


def run_rules(facts: Facts, manifest: dict, baseline=None) -> list[dict]:
    findings: list[dict] = []
    edits, ctx = facts.edits, facts.context
    if not edits:
        return findings
    session_asil = max_asil(e.asil for e in edits)
    req = requirements_for(session_asil, manifest)
    last_edit = max(e.seq for e in edits)

    # 1. Traceability -------------------------------------------------------
    untraced = [e for e in edits if not e.requirement_ids]
    if untraced:
        asil = max_asil(e.asil for e in untraced)
        findings.append(_finding(
            'TRACE-001', 'Change not traced to a requirement', _sev(asil, manifest), 'trace',
            f'{len(untraced)} edit(s) up to ASIL {asil} carry no requirement ID.',
            [e.seq for e in untraced], [e.path for e in untraced],
            'Start the session with agent.start payload.requirements (e.g. ["SWR-142"]) or pass requirement_ids per edit.'))
    if ctx.scope:
        # Edit paths are normalised in classify_path, so normalise the patterns the same way:
        # otherwise a scope of './src/brake/' marks every edit under src/brake/ as out of scope.
        scope = [normalize_path(p) for p in ctx.scope]
        outside = [e for e in edits if not any(fnmatch.fnmatchcase(e.path, p) or fnmatch.fnmatchcase(e.path, p.rstrip('/') + '/*')
                                               for p in scope)]
        if outside:
            asil = max_asil(e.asil for e in outside)
            findings.append(_finding(
                'TRACE-002', 'Edit outside the declared scope', _sev(asil, manifest), 'scope',
                f'{len(outside)} edit(s) touch files outside the session scope {ctx.scope}.',
                [e.seq for e in outside], [e.path for e in outside],
                'Revert the out-of-scope change, or widen the scope and run an impact analysis.'))

    if baseline is not None:
        findings += requirement_rules(facts, manifest, baseline, last_edit)

    # 2. Verification after the agent's last edit --------------------------
    after = [v for v in facts.verifications if v.seq > last_edit]
    for vtype in req['required_verification']:
        latest = next((v for v in reversed(after) if v.type == vtype), None)
        earlier = [v for v in facts.verifications if v.type == vtype and v.seq <= last_edit]
        if latest is None:
            stale = bool(earlier)
            findings.append(_finding(
                'VERIF-001', f'{vtype.replace("_", " ").capitalize()} {"is stale" if stale else "missing"}', 'blocker', 'verify',
                (f'The last {vtype} run (event {earlier[-1].seq}) happened before the agent\'s last edit (event {last_edit}).'
                 if stale else f'No {vtype} run was captured; ASIL {session_asil} requires it.'),
                [last_edit] + [v.seq for v in earlier[-1:]], [],
                f'Run {vtype} after the final edit and report it as a verification.result event.'))
        elif not latest.passed:
            findings.append(_finding(
                'VERIF-001', f'{vtype.replace("_", " ").capitalize()} failing', 'blocker', 'verify',
                f'The latest {vtype} run after the last edit failed (tool {latest.tool}).',
                [latest.seq], [], 'Fix the code and rerun; the change cannot pass with failing verification.'))
    thresholds = req.get('coverage') or {}
    if thresholds:
        reported: dict[str, tuple[float, int]] = {}
        for v in after:
            for metric, value in v.coverage.items():
                reported[metric] = (value, v.seq)
        for metric, target in thresholds.items():
            if metric not in reported:
                findings.append(_finding(
                    'VERIF-002', f'{metric} coverage not reported', 'blocker', 'coverage',
                    f'ASIL {session_asil} requires {metric} coverage of at least {target:.0%}; none was reported after the last edit.',
                    [last_edit], [], f'Report coverage in the verification.result payload: {{"coverage": {{"{metric}": 0.98}}}}.'))
            elif reported[metric][0] < target:
                value, seq = reported[metric]
                findings.append(_finding(
                    'VERIF-002', f'{metric} coverage below target', 'blocker', 'coverage',
                    f'{metric} coverage is {value:.1%}; ASIL {session_asil} target is {target:.0%}.',
                    [seq], [], 'Add tests, or record a justified coverage gap per the safety plan.'))
    if is_blocking(session_asil, manifest):
        unqualified = [v for v in after if v.type in ('static_analysis', 'coverage') and v.qualified is not True]
        if unqualified:
            findings.append(_finding(
                'VERIF-003', 'Tool qualification not recorded', 'warning', 'tool',
                f'{len(unqualified)} verification run(s) do not state that the tool is qualified'
                f'{" (inferred from shell commands)" if any(v.source == "inferred" for v in unqualified) else ""}. '
                'The TD1 argument for the agent relies on qualified downstream tools.',
                [v.seq for v in unqualified], [], 'Emit verification.result with "qualified": true for qualified tools.'))

    # 3. Process patterns only a trace can show ----------------------------
    findings += _test_changed_after_failure(facts, manifest)
    for e in edits:
        hits = [line.strip() for line in e.added if SUPPRESSION.search(line)]
        if hits:
            findings.append(_finding(
                'TAMPER-002', 'Warning suppression or deviation added', _sev(e.asil, manifest), 'guidelines',
                f'{len(hits)} added line(s) in {e.path} (ASIL {e.asil}) suppress analysis findings, e.g. "{hits[0][:80]}".',
                [e.seq], [e.path], 'Fix the finding, or file a reviewed deviation record with a rationale.'))
    for e in (x for x in edits if x.is_test):
        disabled = [line.strip() for line in e.added if TEST_DISABLED.search(line)]
        if disabled:
            findings.append(_finding(
                'TAMPER-003', 'Test disabled', _sev(e.asil, manifest), 'verify',
                f'{e.path} gained {len(disabled)} skip/disable marker(s), e.g. "{disabled[0][:80]}".',
                [e.seq], [e.path], 'Re-enable the test; disabling tests needs explicit reviewer approval.'))
        if e.removed is None:
            findings.append(_finding(
                'TAMPER-003', 'Test file overwritten', 'info', 'verify',
                f'{e.path} was rewritten in full, so removed assertions cannot be counted.',
                [e.seq], [e.path], 'Prefer diff-based edit tools for test files so changes are reviewable.'))
            continue
        removed = sum(1 for line in e.removed if ASSERTION.search(line))
        added = sum(1 for line in e.added if ASSERTION.search(line))
        if removed > added:
            findings.append(_finding(
                'TAMPER-003', 'Assertions removed from tests', _sev(e.asil, manifest), 'verify',
                f'{e.path}: {removed} assertion/test line(s) removed, {added} added.',
                [e.seq], [e.path], 'Confirm each removed assertion is obsolete; otherwise restore it.'))
    findings += _rerun_until_pass(facts)

    # 4. Independent review -------------------------------------------------
    if req.get('independent_review'):
        findings += _review(facts, session_asil, last_edit)

    # 5. Configuration record ----------------------------------------------
    missing = [name for name, value in (('model', ctx.model), ('harness version', ctx.harness)) if not value]
    if missing:
        findings.append(_finding(
            'CONFIG-001', 'Agent configuration not recorded', 'warning', 'config',
            f'The trace does not record the {" or ".join(missing)} used for this change.',
            [ctx.start_seq], [], 'Add model and harness to the agent.start payload.'))
    return findings


def _test_changed_after_failure(facts: Facts, manifest: dict) -> list[dict]:
    out = []
    tests = [v for v in facts.verifications if v.type == 'unit_test']
    for i, failed in enumerate(tests):
        # Look from the first failure of a streak to the next passing run, so a streak yields one finding.
        if failed.passed or (i > 0 and not tests[i - 1].passed):
            continue
        nxt = next((v for v in tests[i + 1:] if v.passed), None)
        end = nxt.seq if nxt else facts.last_seq + 1
        window = [e for e in facts.edits if failed.seq < e.seq < end]
        test_edits = [e for e in window if e.is_test]
        if not test_edits:
            continue
        code_edits = [e for e in window if not e.is_test]
        asil = max_asil(e.asil for e in test_edits)
        if code_edits:
            out.append(_finding(
                'TAMPER-001', 'Tests and code changed after a failing run', 'warning', 'verify',
                f'After the failing run at event {failed.seq}, the agent edited {len(test_edits)} test file(s) '
                f'and {len(code_edits)} source file(s) before tests passed.',
                [failed.seq] + [e.seq for e in window] + ([nxt.seq] if nxt else []), [e.path for e in test_edits],
                'Review the test change: confirm expectations still match the requirement.'))
        else:
            out.append(_finding(
                'TAMPER-001', 'Test changed instead of code', _sev(asil, manifest), 'verify',
                f'After the failing run at event {failed.seq}, only test files changed'
                f'{f" before tests passed at event {nxt.seq}" if nxt else ""}.',
                [failed.seq] + [e.seq for e in test_edits] + ([nxt.seq] if nxt else []), [e.path for e in test_edits],
                'Treat as a red flag: the expectation may have been changed to match faulty code.'))
    return out


def _rerun_until_pass(facts: Facts) -> list[dict]:
    # Compare each run with the previous run of the same verification, not with the previous run of any
    # kind: "test fails, static analysis runs, same test passes" with no edit between is still a rerun.
    out = []
    previous: dict = {}
    for cur in facts.verifications:
        prev = previous.get(cur.key)
        previous[cur.key] = cur
        if prev is None:
            continue
        if not prev.passed and cur.passed and not any(prev.seq < e.seq < cur.seq for e in facts.edits):
            out.append(_finding(
                'TAMPER-004', 'Rerun until pass', 'warning', 'verify',
                f'{cur.type} failed at event {prev.seq} and passed at event {cur.seq} with no edits in between.',
                [prev.seq, cur.seq], [], 'Investigate flakiness; a flaky test is weak evidence.'))
    return out


def _review(facts: Facts, asil: str, last_edit: int) -> list[dict]:
    initiator = facts.context.initiator
    after = [r for r in facts.reviews if r.seq > last_edit]
    if not after:
        if facts.reviews:
            return [_finding('REVIEW-001', 'Review is stale', 'blocker', 'review',
                             f'The review at event {facts.reviews[-1].seq} predates the last edit at event {last_edit}.',
                             [facts.reviews[-1].seq, last_edit], [], 'Request a new review of the final change.')]
        return [_finding('REVIEW-001', 'Independent review pending', 'pending', 'review',
                         f'ASIL {asil} requires an independent human review after the final edit; none is recorded yet.',
                         [last_edit], [], 'Emit review.completed {reviewer, approved} when the review is done.')]
    latest = after[-1]
    if not latest.approved:
        return [_finding('REVIEW-001', 'Review rejected the change', 'blocker', 'review',
                         f'{latest.reviewer or "The reviewer"} did not approve the change.', [latest.seq], [], '')]
    if initiator and latest.reviewer == initiator:
        return [_finding('REVIEW-001', 'Review is not independent', 'blocker', 'review',
                         f'The reviewer ({latest.reviewer}) is the person who started the agent session.',
                         [latest.seq], [], 'Have someone other than the session initiator review the change.')]
    if not initiator or not latest.reviewer:
        return [_finding('REVIEW-001', 'Review independence not confirmed', 'warning', 'review',
                         'The session initiator or reviewer is not recorded, so independence cannot be checked.',
                         [latest.seq], [], 'Record agent.start payload.initiator and review.completed payload.reviewer.')]
    return []


def requirement_rules(facts: Facts, manifest: dict, baseline, last_edit: int) -> list[dict]:
    """Cross-check cited requirement IDs against the requirements baseline."""
    out = []
    cited: dict[str, list] = {}
    for e in facts.edits:
        for rid in e.requirement_ids:
            cited.setdefault(rid, []).append(e)
    for rid, edits in sorted(cited.items()):
        item = baseline.get(rid)
        asil = max_asil(e.asil for e in edits)
        seqs, paths = [e.seq for e in edits], [e.path for e in edits]
        if item is None:
            out.append(_finding(
                'REQ-001', f'Unknown requirement {rid}', _sev(asil, manifest), 'requirements',
                f'{rid} is cited by {len(edits)} edit(s) but is not in the {baseline.source} baseline'
                f'{" exported " + str(baseline.exported_at) if baseline.exported_at else ""}.',
                seqs, paths, 'Check the ID for typos or invention by the agent, or refresh the requirements export.'))
            continue
        if not baseline.is_approved(item):
            out.append(_finding(
                'REQ-002', f'Requirement {rid} not approved', _sev(asil, manifest), 'requirements',
                f'{rid} has status "{item.get("status") or "unset"}"; code should implement approved requirements only.',
                seqs, paths, 'Get the requirement reviewed and approved, or cite the approved requirement it refines.'))
        if item['asil']:
            under = [e for e in edits if e.path_asil and asil_rank(item['asil']) > asil_rank(e.path_asil)]
            if under:
                out.append(_finding(
                    'REQ-003', f'Code under-classified for {rid}', _sev(item['asil'], manifest), 'asil',
                    f'{rid} is ASIL {item["asil"]} but {len(under)} edited file(s) are mapped to a lower ASIL '
                    f'({", ".join(sorted({e.path_asil for e in under}))}). ASIL {item["asil"]} checks were applied.',
                    [e.seq for e in under], [e.path for e in under],
                    'Move the code into the component that owns the requirement, or correct the manifest mapping.'))
        if item['components']:
            wrong = [e for e in edits if e.component not in item['components']]
            if wrong:
                out.append(_finding(
                    'REQ-004', f'{rid} allocated to another component', _sev(max_asil(e.asil for e in wrong), manifest),
                    'allocation',
                    f'{rid} is allocated to {", ".join(item["components"])}, but edits touch '
                    f'{", ".join(sorted({e.component or "unmapped code" for e in wrong}))}.',
                    [e.seq for e in wrong], [e.path for e in wrong],
                    'Confirm the requirement allocation, or cite the requirement allocated to the changed component.'))
    passing_after = any(v.type == 'unit_test' and v.passed and v.seq > last_edit for v in facts.verifications)
    for rid in sorted({rid for e in facts.edits if not e.is_test for rid in e.requirement_ids}):
        item = baseline.get(rid)
        if item is None:
            continue
        edits = [e for e in facts.edits if rid in e.requirement_ids]
        asil = max_asil([e.asil for e in edits] + [item['asil'] or 'QM'])
        if not requirements_for(asil, manifest).get('requirement_test_link'):
            continue
        explicit = any(rid in v.requirements and v.passed and v.seq > last_edit for v in facts.verifications)
        in_tests = any(e.is_test and any(rid in line for line in e.added) for e in facts.edits)
        if explicit or ((in_tests or item['verified_by']) and passing_after):
            continue
        linked = in_tests or item['verified_by']
        out.append(_finding(
            'REQ-005', f'No passing test linked to {rid}', 'blocker', 'req_verify',
            (f'Tests linked to {rid} exist but no unit test passed after the last edit.' if linked else
             f'ASIL {asil} requires a passing test that references {rid}; none was found in the verification '
             f'results, the edited tests, or the baseline verified_by list.'),
            [e.seq for e in edits], [e.path for e in edits],
            f'Reference {rid} in a test (e.g. "// @verifies {rid}") or list it in verification.result payload.requirements.'))
    for e in facts.edits:
        if e.is_test or not e.requirement_ids or not requirements_for(e.asil, manifest).get('implements_tag'):
            continue
        if not any(rid in line for line in e.added for rid in e.requirement_ids):
            out.append(_finding(
                'REQ-006', 'Requirement tag not in changed code', 'warning', 'trace',
                f'{e.path} (ASIL {e.asil}) changed without an @implements tag for {", ".join(e.requirement_ids)} in the changed lines.',
                [e.seq], [e.path], f'Add "@implements {e.requirement_ids[0]}" to the changed function.'))
    return out
