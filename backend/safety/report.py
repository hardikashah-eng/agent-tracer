"""Verdicts, tamper-evident evidence digests and Markdown output for the ISO 26262 rule pack."""
from __future__ import annotations

import hashlib
import json

from .extract import extract
from .manifest import load_manifest, manifest_digest, max_asil, requirements_for
from .requirements import Baseline, load_baseline
from .rules import run_rules

ENGINE = 'iso26262-rules-v1'
SEVERITY_ORDER = {'blocker': 0, 'pending': 1, 'warning': 2, 'info': 3}
LIMITATIONS = [
    'Evidence support for a functional safety assessor, not an ISO 26262 compliance or qualification certificate.',
    'Only captured events are checked; uninstrumented edits or verification runs are invisible.',
    'Edits and verification runs inferred from tool calls are heuristic; explicit file.edit and verification.result events are preferred.',
    'Coverage targets, review independence and blocking thresholds come from the manifest and must match your safety plan.',
]


def trace_digest(events: list) -> str:
    """Hash chain over the captured events, so later edits to the stored trace are detectable."""
    digest = '0' * 64
    for e in sorted(events, key=lambda x: x.get('seq', 0)):
        body = json.dumps({k: e.get(k) for k in ('seq', 'kind', 'name', 'call_id', 'payload')}, sort_keys=True, default=str)
        digest = hashlib.sha256((digest + body).encode('utf-8')).hexdigest()
    return digest


def _verdict(findings: list[dict], has_edits: bool, strict: bool) -> str:
    if not has_edits:
        return 'no_code_changes'
    severities = {f['severity'] for f in findings}
    if 'blocker' in severities or (strict and 'warning' in severities):
        return 'fail'
    if 'pending' in severities:
        return 'pending_review'
    return 'pass'


def _tool_confidence(verdict: str, findings: list[dict], facts, asil: str, manifest: dict) -> dict:
    reasons = [f"{f['rule']}: {f['title']}" for f in findings
               if f['severity'] == 'blocker' or f['rule'].startswith(('TAMPER', 'VERIF-003'))]
    required = requirements_for(asil, manifest)['required_verification']
    inferred = sorted({v.type for v in facts.verifications if v.source == 'inferred' and v.type in required})
    if inferred:
        reasons.append(f'Verification inferred from shell commands, not reported explicitly: {", ".join(inferred)}')
    supported = verdict in ('pass', 'pending_review') and not reasons
    return {
        'tool_impact': 'TI2 (assumed: a coding agent can introduce errors into safety-related code)',
        'tool_error_detection': 'TD1 supported by this change\'s evidence' if supported else 'TD1 not established',
        'tool_confidence_level': 'TCL1 argument supported (assessor sign-off required)' if supported else 'TCL not established',
        'reasons': reasons,
    }


def _baseline(requirements, manifest) -> Baseline | None:
    if requirements is None or isinstance(requirements, Baseline):
        return requirements
    return load_baseline(requirements, manifest.get('approved_statuses'))


def _escalate(facts, baseline: Baseline) -> None:
    """An edit inherits the highest ASIL of the requirements it implements."""
    for e in facts.edits:
        known = [baseline.get(r) for r in e.requirement_ids]
        e.asil = max_asil([e.asil] + [item['asil'] for item in known if item and item['asil']])


def _requirement_summary(facts, baseline: Baseline) -> list[dict]:
    ids = sorted({r for e in facts.edits for r in e.requirement_ids} | set(facts.context.requirement_ids))
    out = []
    for rid in ids:
        item = baseline.get(rid)
        out.append({'id': rid, 'known': item is not None, 'status': item.get('status') if item else None,
                    'approved': baseline.is_approved(item) if item else False, 'asil': item['asil'] if item else None,
                    'asil_decomposed_from': item.get('asil_decomposed_from') if item else None,
                    'components': item['components'] if item else [], 'title': item.get('title') if item else None})
    return out


def check_session(session: dict, manifest: dict | None = None, *, strict: bool = False, requirements=None) -> dict:
    """Check one session. ``requirements`` is an optional baseline (path, dict or Baseline) that enables REQ rules."""
    manifest = manifest if manifest and 'asil_requirements' in manifest else load_manifest(manifest)
    baseline = _baseline(requirements, manifest)
    events = session.get('events') or []
    facts = extract(events, manifest, session.get('metadata') or {})
    if baseline is not None:
        _escalate(facts, baseline)
    findings = run_rules(facts, manifest, baseline)
    findings.sort(key=lambda f: (SEVERITY_ORDER[f['severity']], f['rule'], f['evidence_seqs'][:1]))
    asil = max_asil(e.asil for e in facts.edits) if facts.edits else 'QM'
    verdict = _verdict(findings, bool(facts.edits), strict)
    report = {
        'session_id': session.get('id'),
        'engine': ENGINE,
        'verdict': verdict,
        'strict': strict,
        'asil': asil,
        'components': sorted({e.component for e in facts.edits if e.component}),
        'requirement_ids': sorted({r for e in facts.edits for r in e.requirement_ids} | set(facts.context.requirement_ids)),
        'requirements': _requirement_summary(facts, baseline) if baseline is not None else None,
        'counts': {s: sum(1 for f in findings if f['severity'] == s) for s in SEVERITY_ORDER},
        'edits': [{'seq': e.seq, 'path': e.path, 'asil': e.asil, 'path_asil': e.path_asil, 'component': e.component,
                   'is_test': e.is_test, 'requirement_ids': e.requirement_ids,
                   'lines_added': len(e.added), 'lines_removed': None if e.removed is None else len(e.removed),
                   'source': e.source} for e in facts.edits],
        'verifications': [{'seq': v.seq, 'type': v.type, 'passed': v.passed, 'tool': v.tool, 'qualified': v.qualified,
                           'coverage': v.coverage, 'source': v.source} for v in facts.verifications],
        'reviews': [{'seq': r.seq, 'reviewer': r.reviewer, 'approved': r.approved} for r in facts.reviews],
        'configuration': {'model': facts.context.model, 'harness': facts.context.harness,
                          'initiator': facts.context.initiator, 'scope': facts.context.scope},
        'findings': findings,
        'tool_confidence': _tool_confidence(verdict, findings, facts, asil, manifest),
        'analyzed_through_seq': facts.last_seq,
        'limitations': LIMITATIONS,
    }
    evidence = {'trace_digest': trace_digest(events), 'manifest_digest': manifest_digest(manifest), 'engine': ENGINE,
                'requirements_digest': baseline.digest if baseline is not None else None,
                'requirements_source': ({'source': baseline.source, 'exported_at': baseline.exported_at}
                                        if baseline is not None else None)}
    evidence['report_digest'] = hashlib.sha256(json.dumps(
        {**evidence, 'verdict': verdict, 'findings': findings}, sort_keys=True, default=str).encode('utf-8')).hexdigest()
    report['evidence'] = evidence
    return report


def check_sessions(sessions: list[dict], manifest: dict | None = None, *, strict: bool = False, requirements=None) -> dict:
    manifest = load_manifest(manifest) if not (manifest and 'asil_requirements' in manifest) else manifest
    baseline = _baseline(requirements, manifest)
    reports = [check_session(s, manifest, strict=strict, requirements=baseline) for s in sessions]
    verdicts = [r['verdict'] for r in reports]
    overall = ('fail' if 'fail' in verdicts else 'pending_review' if 'pending_review' in verdicts
               else 'pass' if 'pass' in verdicts else 'no_code_changes')
    return {'engine': ENGINE, 'verdict': overall, 'sessions': reports,
            'summary': {v: verdicts.count(v) for v in ('pass', 'pending_review', 'fail', 'no_code_changes')}}


def _req_line(r: dict) -> str:
    if not r['requirement_ids']:
        return 'none recorded'
    if r.get('requirements') is None:
        return ', '.join(r['requirement_ids']) + ' (not checked against a baseline)'
    parts = []
    for q in r['requirements']:
        if not q['known']:
            parts.append(f"{q['id']} (unknown)")
        else:
            parts.append(f"{q['id']} ({q['status'] or 'no status'}, ASIL {q['asil'] or '?'})")
    return ', '.join(parts)


def _cell(value) -> str:
    return str(value).replace('|', '\\|').replace('\n', ' ')


def to_markdown(result: dict) -> str:
    reports = result['sessions'] if 'sessions' in result else [result]
    lines = ['# ISO 26262 evidence check', '']
    if 'sessions' in result:
        lines += [f"**Overall verdict: {result['verdict'].upper()}** — "
                  + ', '.join(f'{n} {k.replace("_", " ")}' for k, n in result['summary'].items() if n), '',
                  '| Session | ASIL | Verdict | Blockers | Pending | Warnings |', '|---|---|---|---|---|---|']
        lines += [f"| {_cell(r['session_id'])} | {r['asil']} | {r['verdict']} | {r['counts']['blocker']} | "
                  f"{r['counts']['pending']} | {r['counts']['warning']} |" for r in reports]
        lines.append('')
    for r in reports:
        lines += [f"## Session {r['session_id']} — {r['verdict'].upper()} (ASIL {r['asil']})", '',
                  f"- Components: {', '.join(r['components']) or 'none (default ASIL)'}",
                  f"- Requirements: {_req_line(r)}",
                  f"- Edits: {len(r['edits'])} ({sum(1 for e in r['edits'] if e['is_test'])} test files); "
                  f"verification runs: {len(r['verifications'])}; reviews: {len(r['reviews'])}",
                  f"- Agent: model {r['configuration']['model'] or 'unknown'}, harness {r['configuration']['harness'] or 'unknown'}", '']
        if r['findings']:
            lines += ['| Severity | Rule | Finding | Files | Events |', '|---|---|---|---|---|']
            lines += [f"| {f['severity']} | {f['rule']} | {_cell(f['title'])} | {_cell(', '.join(f['paths']) or '—')} | "
                      f"{', '.join(map(str, f['evidence_seqs'])) or '—'} |" for f in r['findings']]
            lines.append('')
            for f in r['findings']:
                lines += [f"**{f['rule']} — {f['title']}** ({f['severity']}). {f['observation']} "
                          f"*{f['clause']}.* {f['remediation']}".rstrip(), '']
        elif r['verdict'] != 'no_code_changes':
            lines += ['No findings.', '']
        tc = r['tool_confidence']
        lines += ['**Tool confidence (ISO 26262-8 §11):** ' + f"{tc['tool_impact']}; {tc['tool_error_detection']}; "
                  f"{tc['tool_confidence_level']}.", '']
        if tc['reasons']:
            lines += ['Why TD1 is not established:', ''] + [f'- {_cell(x)}' for x in tc['reasons']] + ['']
        ev = r['evidence']
        req_ev = f", requirements `{ev['requirements_digest'][:16]}`" if ev.get('requirements_digest') else ''
        lines += [f"Evidence: trace `{ev['trace_digest'][:16]}`, manifest `{ev['manifest_digest'][:16]}`{req_ev}, "
                  f"report `{ev['report_digest'][:16]}` ({ev['engine']}).", '']
    lines += ['---', ''] + [f'- {x}' for x in LIMITATIONS]
    return '\n'.join(lines) + '\n'
