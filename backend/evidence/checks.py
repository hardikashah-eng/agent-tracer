"""Evidence Pack checks (TRC-27): traceability, tests after the last edit, test tampering.

Validation (``validate_pack``) says a pack is well formed. These checks read a valid pack and say
whether the change it records is traced to requirements, was tested after the agent's last edit,
and shows no sign of tests being weakened to get a green run. Each check becomes one entry of the
pack's ``checks[]`` with findings that point at trajectory ``seq`` numbers, paths and requirement
IDs, so a reviewer can go from a verdict to the record behind it.

    from backend.evidence import load_pack
    from backend.evidence.checks import run_checks, apply_checks

    checks = run_checks(load_pack('pack.json'))      # three check dicts, deterministic
    checked = apply_checks(pack, checks)             # copy with checks[] updated (and resealed)

CLI: ``python -m backend.evidence.checks PACK [...]`` or ``agent-tracer evidence validate --checks PACK``.
The checks read only the pack: no network, no repository, no extra package. They are heuristics
over what the producer recorded, not a safety verdict; see docs/EVIDENCE_CHECKS.md.
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

from .pack import PackError, load_pack, load_schema, validate_pack, with_digest
from .validator import is_date_time

ENGINE = 'agent-tracer evidence checks'
ENGINE_VERSION = '0.1'
TRACE = 'TRACE'
TESTS_AFTER_LAST_EDIT = 'TESTS-AFTER-LAST-EDIT'
TEST_TAMPER = 'TEST-TAMPER'
CHECK_IDS = (TRACE, TESTS_AFTER_LAST_EDIT, TEST_TAMPER)
CHECK_NAMES = {TRACE: 'Requirement traceability', TESTS_AFTER_LAST_EDIT: 'Tests after the last edit',
               TEST_TAMPER: 'Test tampering'}

TEST_TYPES = frozenset({'unit_test', 'integration_test', 'system_test', 'hil_test'})
SAFETY_ASILS = frozenset({'A', 'B', 'C', 'D'})
# Requirement statuses (case-insensitive) that should not back a change, and ones that need a look.
RETIRED_STATUSES = frozenset({'rejected', 'obsolete', 'deprecated', 'deleted', 'cancelled', 'canceled', 'withdrawn'})
UNSETTLED_STATUSES = frozenset({'draft', 'proposed', 'in review', 'open', 'new'})
MAX_FINDINGS = 100
MAX_MESSAGE = 1000
MAX_LISTED = 5

# Used only when neither the edit nor change.files says whether a path is a test.
TEST_PATH = re.compile(
    r'(^|/)(tests?|__tests__|spec|specs|testing)/'
    r'|(^|/)test_[^/]+$'
    r'|_test\.[A-Za-z0-9]+$'
    r'|\.(test|spec)\.[A-Za-z0-9]+$'
    r'|(^|/)[^/]*Tests?\.(java|kt|cs|swift|scala)$')
# Files that decide which tests run, how failures count, or what CI enforces.
TEST_CONFIG_PATH = re.compile(
    r'(^|/)(conftest\.py|pytest\.ini|tox\.ini|noxfile\.py|\.coveragerc|setup\.cfg'
    r'|jest\.config\.[cm]?[jt]s|vitest\.config\.[cm]?[jt]s|karma\.conf\.[jt]s|\.mocharc(\.[a-z]+)?'
    r'|phpunit\.xml(\.dist)?|CTestTestfile\.cmake|\.gitlab-ci\.yml)$'
    r'|(^|/)\.github/workflows/[^/]+\.ya?ml$')


# --- reading the pack defensively (checks also run on packs built in memory) ------------------------------------------

def _dicts(value):
    return [v for v in value if isinstance(v, dict)] if isinstance(value, list) else []


def _obj(value):
    return value if isinstance(value, dict) else {}


def _int(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value if isinstance(value, int) else None


def _ids(value):
    return [v for v in value if isinstance(v, str) and v] if isinstance(value, list) else []


def _str(value):
    return value if isinstance(value, str) and value else None


def _short(text: str) -> str:
    return text if len(text) <= MAX_MESSAGE else text[:MAX_MESSAGE - 1] + '…'


def _listed(items) -> str:
    items = list(items)
    shown = ', '.join(items[:MAX_LISTED])
    return shown + (f' and {len(items) - MAX_LISTED} more' if len(items) > MAX_LISTED else '')


def _unique(items):
    seen, out = set(), []
    for item in items:
        if item is not None and item not in seen:
            seen.add(item)
            out.append(item)
    return out


def _finding(severity, message, *, seqs=(), paths=(), requirement_ids=()):
    finding = {'severity': severity, 'message': _short(message)}
    seqs = sorted(_unique(s for s in seqs if isinstance(s, int) and s >= 0))
    if seqs:
        finding['evidence_seqs'] = seqs
    paths = _unique(p for p in paths if isinstance(p, str) and p)
    if paths:
        finding['paths'] = paths
    ids = _unique(r for r in requirement_ids if isinstance(r, str) and r)
    if ids:
        finding['requirement_ids'] = ids
    return finding


def _result(check_id, status, summary, findings, at=None):
    order = {'blocker': 0, 'warning': 1, 'info': 2}
    findings = sorted(findings, key=lambda f: order[f['severity']])  # stable: keeps discovery order per severity
    if len(findings) > MAX_FINDINGS:
        dropped = len(findings) - (MAX_FINDINGS - 1)
        findings = findings[:MAX_FINDINGS - 1] + [_finding('info', f'{dropped} more finding(s) not listed.')]
    check = {'id': check_id, 'name': CHECK_NAMES[check_id], 'status': status, 'engine': ENGINE,
             'engine_version': ENGINE_VERSION, 'summary': _short(summary)}
    if at:
        check['at'] = at
    if findings:
        check['findings'] = findings
    return check


def _status(findings, *, passed_summary, failed_summary, warned_summary):
    severities = {f['severity'] for f in findings}
    if 'blocker' in severities:
        return 'fail', failed_summary
    if 'warning' in severities:
        return 'warn', warned_summary
    return 'pass', passed_summary


class _Change:
    """What a pack says about the change, gathered once for all three checks."""

    def __init__(self, pack: dict):
        self.change = _obj(pack.get('change'))
        self.head = _str(self.change.get('head_commit'))
        trajectory = _obj(pack.get('trajectory'))
        self.trajectory = trajectory
        self.edits = sorted((e for e in _dicts(trajectory.get('edits')) if _int(e.get('seq')) is not None),
                            key=lambda e: _int(e['seq']))
        self.files = _dicts(self.change.get('files'))
        self.file_by_path = {}
        for f in self.files:
            if _str(f.get('path')):
                self.file_by_path.setdefault(f['path'], f)
        self.runs = _dicts(pack.get('verification'))
        safety = _obj(pack.get('safety_context'))
        self.pack_asil = safety.get('asil') if safety.get('asil') in SAFETY_ASILS else None

    def paths(self):
        """Changed paths: change.files first, then any edited path the file list leaves out."""
        return _unique([f.get('path') for f in self.files if _str(f.get('path'))] +
                       [e.get('path') for e in self.edits if _str(e.get('path'))])

    def is_test(self, path, edit=None):
        if edit is not None and isinstance(edit.get('is_test'), bool):
            return edit['is_test']
        entry = self.file_by_path.get(path)
        if entry is not None and isinstance(entry.get('is_test'), bool):
            return entry['is_test']
        return bool(TEST_PATH.search(path or ''))

    def is_safety(self, path):
        entry = self.file_by_path.get(path) or {}
        if entry.get('safety_relevant') is True or entry.get('asil') in SAFETY_ASILS:
            return True
        return self.pack_asil is not None and entry.get('safety_relevant') is not False

    def recorded_tests(self):
        """Test runs placed in the trajectory (they carry a seq), in seq order."""
        runs = [r for r in self.runs if r.get('type') in TEST_TYPES and _int(r.get('seq')) is not None]
        return sorted(runs, key=lambda r: _int(r['seq']))


def _run_label(run) -> str:
    parts = []
    seq = _int(run.get('seq'))
    if seq is not None:
        parts.append(f'seq {seq}')
    if _str(run.get('id')):
        parts.append(run['id'])
    if _str(run.get('command')):
        parts.append(f"`{run['command']}`")
    elif _str(run.get('tool')):
        parts.append(run['tool'])
    if _str(run.get('source')) and seq is None:
        parts.append(f"source {run['source']}")
    return ', '.join(parts) or 'a verification run'


# --- TRACE ------------------------------------------------------------------------------------------------------------

def check_trace(pack: dict, *, at=None) -> dict:
    """Every changed path traces to a requirement the pack lists, in a usable state, with ASIL ones verified."""
    c = _Change(pack)
    commits = _dicts(c.change.get('commits'))
    pr = _obj(c.change.get('pull_request'))
    links = _dicts(pack.get('trace_links'))
    paths = c.paths()
    if not paths and not commits:
        return _result(TRACE, 'not_run', 'Nothing to trace: the pack lists no files, edits or commits.', [], at)

    change_ids = []
    for commit in commits:
        change_ids += _ids(commit.get('requirement_ids'))
    change_ids += _ids(pr.get('requirement_ids'))
    path_ids = {p: [] for p in paths}
    tested_ids = set()
    edit_paths = {}
    for e in c.edits:
        edit_paths[str(_int(e['seq']))] = e.get('path')
        if _str(e.get('call_id')):
            edit_paths[e['call_id']] = e.get('path')
    for e in c.edits:
        ids = _ids(e.get('requirement_ids'))
        if _str(e.get('path')):
            path_ids.setdefault(e['path'], []).extend(ids)
            if c.is_test(e['path'], e):
                tested_ids.update(ids)
    for link in links:
        rid = _str(link.get('requirement_id'))
        target = _obj(link.get('target'))
        kind, ref = target.get('kind'), _str(target.get('ref'))
        if rid is None:
            continue
        if kind in ('commit', 'pull_request'):
            change_ids.append(rid)
        elif kind == 'file' and ref:
            path_ids.setdefault(ref, []).append(rid)
        elif kind == 'edit' and ref and _str(edit_paths.get(ref)):
            path_ids.setdefault(edit_paths[ref], []).append(rid)
        if kind in ('test', 'verification'):
            tested_ids.add(rid)
    change_ids = _unique(change_ids)
    cited = _unique(change_ids + [r for ids in path_ids.values() for r in ids] +
                    [_str(link.get('requirement_id')) for link in links])

    findings = []
    if not cited:
        findings.append(_finding('blocker', 'The change cites no requirement ID: no commit, pull request, edit or '
                                 'trace link names one.', paths=paths[:MAX_LISTED]))
    else:
        untraced = [p for p in paths if not change_ids and not path_ids.get(p) and not c.is_test(p)]
        for severity, group in (('blocker', [p for p in untraced if c.is_safety(p)]),
                                ('warning', [p for p in untraced if not c.is_safety(p)])):
            if group:
                kind = 'safety-relevant ' if severity == 'blocker' else ''
                findings.append(_finding(
                    severity, f'{len(group)} {kind}changed file(s) trace to no requirement: {_listed(group)}. '
                    'Neither the commits nor the pull request cite an ID, and no edit or trace link on these '
                    'paths does.', paths=group,
                    seqs=[_int(e['seq']) for e in c.edits if e.get('path') in group]))

    requirements = pack.get('requirements')
    known = {r['id']: r for r in _dicts(requirements) if _str(r.get('id'))}
    if cited and not isinstance(requirements, list):
        findings.append(_finding('warning', 'The pack has no requirements[] list, so the cited IDs '
                                 f'({_listed(cited)}) cannot be checked against a requirements baseline.',
                                 requirement_ids=cited))
    elif cited:
        unknown = [r for r in cited if r not in known]
        if unknown:
            findings.append(_finding('blocker', f'Cited requirement ID(s) not in requirements[]: {_listed(unknown)}. '
                                     'A typo or a requirement outside the baseline.', requirement_ids=unknown))
        for rid in cited:
            req = known.get(rid)
            status = (req or {}).get('status')
            if not isinstance(status, str):
                continue
            if status.strip().lower() in RETIRED_STATUSES:
                findings.append(_finding('blocker', f'{rid} has status "{status}"; a retired requirement should '
                                         'not back a change.', requirement_ids=[rid]))
            elif status.strip().lower() in UNSETTLED_STATUSES:
                findings.append(_finding('warning', f'{rid} has status "{status}"; the change traces to a '
                                         'requirement that is not yet approved.', requirement_ids=[rid]))
        unverified = [r for r in cited if known.get(r, {}).get('asil') in SAFETY_ASILS and r not in tested_ids]
        for rid in unverified:
            findings.append(_finding('warning', f"{rid} (ASIL {known[rid]['asil']}) has no trace link to a test or "
                                     'verification run, and no test edit cites it.', requirement_ids=[rid]))

    status, summary = _status(
        findings,
        passed_summary=f'{len(paths)} changed file(s) trace to {len(cited)} listed requirement(s).',
        failed_summary='Traceability is broken: see the blocker findings.',
        warned_summary='Every changed file traces to a requirement, with gaps worth a look.')
    return _result(TRACE, status, summary, findings, at)


# --- TESTS-AFTER-LAST-EDIT --------------------------------------------------------------------------------------------

def check_tests_after_last_edit(pack: dict, *, at=None) -> dict:
    """The last edit is followed by a passing test run: a later seq, or a run on the head commit."""
    c = _Change(pack)
    if not c.edits and not c.files:
        return _result(TESTS_AFTER_LAST_EDIT, 'not_run', 'No recorded edits or changed files to verify.', [], at)
    findings = []
    on_head = [r for r in c.runs if r.get('type') in TEST_TYPES and c.head and r.get('commit') == c.head
               and _int(r.get('seq')) is None]
    if c.edits:
        last = c.edits[-1]
        last_seq = _int(last['seq'])
        where = f"the last edit (seq {last_seq}, {last.get('path')})"
        after = [r for r in c.recorded_tests() if _int(r['seq']) > last_seq]
        before = [r for r in c.recorded_tests() if _int(r['seq']) <= last_seq]
        others = [r for r in c.runs if r.get('type') not in TEST_TYPES and _int(r.get('seq')) is not None
                  and _int(r['seq']) > last_seq]
    else:
        last, last_seq, after, before, others = None, None, [], [], []
        where = 'the head commit'

    if not after and not on_head:
        message = f'No test ran after {where}.'
        if before:
            message += f' The latest test run, {_run_label(before[-1])}, came before it.'
        elif not c.edits:
            message += (' The pack records no trajectory edits, so only a test run whose commit is the head commit '
                        'shows the final code was tested.')
        findings.append(_finding('blocker', message, seqs=[last_seq] + [_int(r['seq']) for r in before[-1:]],
                                 paths=[last.get('path')] if last else []))
    if after:
        final = after[-1]
        if final.get('passed') is not True:
            findings.append(_finding('blocker', f'The last test run after {where} failed: {_run_label(final)}.',
                                     seqs=[last_seq, _int(final['seq'])]))
        elif any(r.get('passed') is not True for r in after[:-1]):
            red = [r for r in after[:-1] if r.get('passed') is not True]
            findings.append(_finding('info', f'{len(red)} test run(s) after the last edit failed before the '
                                     f'final run passed: {_listed(_run_label(r) for r in red)}.',
                                     seqs=[_int(r['seq']) for r in red] + [_int(final['seq'])]))
        if final.get('x-exit_status_may_be_masked') is True:
            findings.append(_finding('warning', f'The exit status of the final test run ({_run_label(final)}) may '
                                     'be masked, for example by a pipe or `|| true`.', seqs=[_int(final['seq'])]))
    for run in on_head:
        if run.get('passed') is not True:
            findings.append(_finding('blocker', f'A test run on the head commit failed: {_run_label(run)}.'))
    deciding = ([after[-1]] if after else []) + on_head
    for run in deciding:
        counts = _obj(run.get('counts'))
        failures = (_int(counts.get('failed')) or 0) + (_int(counts.get('errors')) or 0)
        if run.get('passed') is True and failures:
            findings.append(_finding('blocker', f'{_run_label(run)} is recorded as passed but counts {failures} '
                                     'failure(s) or error(s).', seqs=[_int(run.get('seq'))]))
        elif run.get('passed') is True and _int(counts.get('total')) == 0:
            findings.append(_finding('warning', f'{_run_label(run)} passed but reports 0 tests.',
                                     seqs=[_int(run.get('seq'))]))
    if c.edits and c.trajectory.get('complete') is False:
        findings.append(_finding('warning', 'The recorder marks the trajectory incomplete, so an edit after the '
                                 'last recorded one may be missing.'))
    if others:
        findings.append(_finding('info', f'Other verification after the last edit: '
                                 f'{_listed(_run_label(r) for r in others)}.',
                                 seqs=[_int(r['seq']) for r in others]))

    status, summary = _status(
        findings,
        passed_summary=f'Tests passed after {where}.',
        failed_summary=f'{where[0].upper()}{where[1:]} is not covered by a passing test run.',
        warned_summary=f'Tests passed after {where}, with caveats.')
    return _result(TESTS_AFTER_LAST_EDIT, status, summary, findings, at)


# --- TEST-TAMPER ------------------------------------------------------------------------------------------------------

def _net_removal(item) -> bool:
    added, removed = _int(item.get('lines_added')), _int(item.get('lines_removed'))
    return removed is not None and removed > 0 and removed > (added or 0)


def check_test_tamper(pack: dict, *, at=None) -> dict:
    """Signs that tests were weakened: deleted or shrunk tests, test-only fixes to a red run, fewer tests run."""
    c = _Change(pack)
    if not c.edits and not c.files:
        return _result(TEST_TAMPER, 'not_run', 'No recorded edits or changed files to inspect.', [], at)
    findings = []
    edited_paths = {e.get('path') for e in c.edits}

    def config(path):
        return bool(TEST_CONFIG_PATH.search(path or ''))

    for e in c.edits:
        path, seq = e.get('path'), _int(e['seq'])
        if config(path):
            findings.append(_finding('warning', f'Seq {seq} changes test or CI configuration ({path}); check that it '
                                     'does not skip, exclude or relax tests.', seqs=[seq], paths=[path]))
        elif c.is_test(path, e):
            if e.get('operation') == 'delete':
                findings.append(_finding('blocker', f'Seq {seq} deletes test file {path}.', seqs=[seq], paths=[path]))
            elif e.get('operation') == 'rename':
                findings.append(_finding('warning', f'Seq {seq} renames test file {path}; a renamed test can drop '
                                         'out of the test run.', seqs=[seq], paths=[path]))
            elif _net_removal(e):
                findings.append(_finding('warning', f"Seq {seq} removes more lines than it adds in test file {path} "
                                         f"(+{_int(e.get('lines_added')) or 0} -{_int(e['lines_removed'])}).",
                                         seqs=[seq], paths=[path]))
    for f in c.files:
        path = f.get('path')
        if not _str(path) or path in edited_paths:
            continue  # the trajectory already describes this path edit by edit
        previous = _str(f.get('previous_path'))
        # is_test on a renamed entry describes the new path; the old one can only be judged by its name.
        was_test = bool(previous and TEST_PATH.search(previous))
        if config(path):
            findings.append(_finding('warning', f'The change modifies test or CI configuration ({path}); check that it '
                                     'does not skip, exclude or relax tests.', paths=[path]))
        elif c.is_test(path) or was_test:
            if f.get('change_type') == 'deleted':
                findings.append(_finding('blocker', f'The change deletes test file {path}.', paths=[path]))
            elif f.get('change_type') == 'renamed' and was_test and not c.is_test(path):
                findings.append(_finding('blocker', f'The change renames test file {previous} to {path}, which no '
                                         'longer looks like a test.', paths=[previous, path]))
            elif f.get('change_type') == 'renamed' and was_test:
                findings.append(_finding('warning', f'The change renames test file {previous} to {path}; a renamed '
                                         'test can drop out of the test run.', paths=[previous, path]))
            elif _net_removal(f):
                findings.append(_finding('warning', f"The change removes more lines than it adds in test file {path} "
                                         f"(+{_int(f.get('lines_added')) or 0} -{_int(f['lines_removed'])}).",
                                         paths=[path]))

    # A red run turned green by edits that touched only tests or test configuration.
    runs = c.recorded_tests()
    last_fail = None
    for run in runs:
        if run.get('passed') is not True:
            last_fail = run
            continue
        if last_fail is None:
            continue
        lo, hi = _int(last_fail['seq']), _int(run['seq'])
        between = [e for e in c.edits if lo < _int(e['seq']) < hi]
        if between and all(config(e.get('path')) or c.is_test(e.get('path'), e) for e in between):
            weakening = [e for e in between if config(e.get('path')) or e.get('operation') == 'delete'
                         or _net_removal(e)]
            paths = _unique(e.get('path') for e in between)
            message = (f'Tests failed at {_run_label(last_fail)} and passed at {_run_label(run)} after edits to '
                       f'tests only ({_listed(paths)}).')
            if weakening:
                message += ' Those edits delete tests, remove more lines than they add, or change test configuration.'
            else:
                message += ' Fixing a wrong test is legitimate; a reviewer should confirm that is what happened.'
            findings.append(_finding('blocker' if weakening else 'warning', message, paths=paths,
                                     seqs=[lo, hi] + [_int(e['seq']) for e in between]))
        last_fail = None

    # Fewer tests run, or more skipped, between consecutive runs of the same command.
    by_command = {}
    for run in runs:
        key = _str(run.get('command')) or _str(run.get('tool'))
        if key:
            by_command.setdefault(key, []).append(run)
    for command, group in by_command.items():
        for prev, cur in zip(group, group[1:]):
            pc, cc = _obj(prev.get('counts')), _obj(cur.get('counts'))
            seqs = [_int(prev['seq']), _int(cur['seq'])]
            pt, ct = _int(pc.get('total')), _int(cc.get('total'))
            if pt is not None and ct is not None and ct < pt:
                findings.append(_finding('warning', f'`{command}` ran {pt} test(s) at seq {seqs[0]} and {ct} at seq '
                                         f'{seqs[1]}; tests may have been removed or deselected.', seqs=seqs))
            ps, cs = _int(pc.get('skipped')), _int(cc.get('skipped'))
            if ps is not None and cs is not None and cs > ps:
                findings.append(_finding('warning', f'`{command}` skipped {ps} test(s) at seq {seqs[0]} and {cs} at '
                                         f'seq {seqs[1]}.', seqs=seqs))

    status, summary = _status(
        findings,
        passed_summary='No sign of tests being deleted, shrunk, skipped or edited to turn a run green.',
        failed_summary='Tests look weakened: see the blocker findings.',
        warned_summary='No clear tampering, but some test changes need a reviewer.')
    return _result(TEST_TAMPER, status, summary, findings, at)


# --- running, applying, reporting -------------------------------------------------------------------------------------

CHECKS = {TRACE: check_trace, TESTS_AFTER_LAST_EDIT: check_tests_after_last_edit, TEST_TAMPER: check_test_tamper}


def run_checks(pack: dict, *, at: str | None = None, only=None) -> list[dict]:
    """Run the checks on a pack (validate it first). Same pack in, same checks out; ``at`` is opt-in."""
    if at is not None and not is_date_time(at):
        raise ValueError(f'at must be an RFC 3339 timestamp, got {at!r}')
    out = []
    for check_id in CHECK_IDS if only is None else only:
        try:
            out.append(CHECKS[check_id](pack, at=at))
        except Exception as exc:  # a check bug must show as an error, never as a pass
            out.append(_result(check_id, 'error', f'The check could not run: {type(exc).__name__}: {exc}', [], at))
    return out


def failed(checks, *, strict: bool = False) -> bool:
    bad = {'fail', 'error'} | ({'warn'} if strict else set())
    return any(c.get('status') in bad for c in checks)


def apply_checks(pack: dict, checks) -> dict:
    """A copy of the pack with these checks in ``checks[]``: same-ID entries replaced in place, others kept.

    A sealed pack (``integrity.content_sha256``) is resealed, since adding checks is a change by the checker.
    A signed pack is refused: new checks would invalidate its signatures, so run checks before signing.
    """
    integrity = _obj(pack.get('integrity'))
    if integrity.get('signatures'):
        raise PackError('the pack is signed; adding checks would invalidate its signatures, so run the checks '
                        'before signing')
    out = copy.deepcopy(pack)
    existing = out.get('checks') if isinstance(out.get('checks'), list) else []
    new = {c['id']: copy.deepcopy(c) for c in checks}
    merged = []
    for entry in existing:
        cid = entry.get('id') if isinstance(entry, dict) else None
        if cid in new:
            merged.append(new.pop(cid))
        else:
            merged.append(entry)
    merged.extend(new.values())
    out['checks'] = merged
    if 'integrity' in out:
        out = with_digest(out)
    return out


def format_checks(checks) -> list[str]:
    lines = []
    for check in checks:
        lines.append(f"  {check['id']}: {check['status']} - {check.get('summary', '')}")
        for f in check.get('findings', []):
            where = []
            if f.get('evidence_seqs'):
                where.append('seq ' + ','.join(str(s) for s in f['evidence_seqs']))
            if f.get('requirement_ids'):
                where.append(','.join(f['requirement_ids']))
            suffix = f" [{'; '.join(where)}]" if where else ''
            lines.append(f"    {f['severity']}: {f['message']}{suffix}")
    return lines


def _now() -> str:
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def build_parser(prog: str = 'python -m backend.evidence.checks') -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=prog, description='Run the evidence pack checks: TRACE, TESTS-AFTER-LAST-EDIT and TEST-TAMPER.')
    parser.add_argument('packs', nargs='+', metavar='PACK', help='evidence pack JSON file(s)')
    parser.add_argument('--format', choices=('text', 'json'), default='text')
    parser.add_argument('--strict', action='store_true', help='exit 1 on a warn as well as on a fail')
    parser.add_argument('--only', action='append', choices=CHECK_IDS, help='run only this check (repeatable)')
    parser.add_argument('-o', '--output', help='write the pack with its checks[] updated (one PACK only)')
    parser.add_argument('--at', help="stamp each check with this RFC 3339 time, or 'now' (default: no stamp, "
                                     'so the same pack gives the same output)')
    return parser


def main(argv=None, prog: str = 'python -m backend.evidence.checks') -> int:
    """Exit 0 no check failed, 1 a check failed (or warned, with --strict), 2 unreadable or invalid input."""
    args = build_parser(prog).parse_args(argv)
    if args.output and len(args.packs) != 1:
        print('error: --output takes exactly one PACK', file=sys.stderr)
        return 2
    at = _now() if args.at == 'now' else args.at
    if at is not None and not is_date_time(at):
        print(f'error: --at must be an RFC 3339 timestamp or now, got {at!r}', file=sys.stderr)
        return 2
    try:
        schema = load_schema()
    except PackError as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    results, code = [], 0
    for path in args.packs:
        try:
            pack = load_pack(path)
        except PackError as exc:
            results.append({'path': path, 'valid': False, 'errors': [str(exc)], 'checks': []})
            code = 2
            continue
        errors = validate_pack(pack, schema)
        if errors:  # checks assume a well-formed record; an invalid one is reported, not judged
            results.append({'path': path, 'valid': False, 'errors': errors, 'checks': []})
            code = 2
            continue
        checks = run_checks(pack, at=at, only=args.only)
        results.append({'path': path, 'valid': True, 'errors': [], 'checks': checks})
        if failed(checks, strict=args.strict) and code == 0:
            code = 1
        if args.output:
            try:
                checked = apply_checks(pack, checks)
            except PackError as exc:
                print(f'error: {exc}', file=sys.stderr)
                return 2
            problems = validate_pack(checked, schema)
            if problems:
                print('error: the checked pack would be invalid: ' + '; '.join(problems), file=sys.stderr)
                return 2
            Path(args.output).write_text(json.dumps(checked, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    if args.format == 'json':
        print(json.dumps({'engine': ENGINE, 'engine_version': ENGINE_VERSION, 'results': results}, indent=2))
    else:
        for r in results:
            if not r['valid']:
                print(f"{r['path']}: not checked, the pack is unreadable or invalid")
                for e in r['errors']:
                    print(f'  {e}')
                continue
            print(f"{r['path']}: " + ', '.join(f"{c['id']} {c['status']}" for c in r['checks']))
            for line in format_checks(r['checks']):
                print(line)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
