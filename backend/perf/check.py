"""PERF rule pack: HIL impact prediction, HIL evidence checks and verdicts for agent sessions.

Events used (all optional; the more a harness reports, the stronger the evidence):
  file.edit / edit tool calls   code changes (shared with the ISO 26262 pack)
  build.metrics                 {metrics: {name: {baseline, candidate}}, task?}  cheap static measurements
  build.completed / vcs.commit  {build} or {sha}: the build that was measured
  alternative.evaluated         {task, chosen, candidates: [{id, summary, predicted_score, measured, passed_tests, rejected_reason}]}
  hil.plan                      {scenarios, repetitions, rationale}: the HIL scope the harness used
  hil.result                    {rig, hardware, build, baseline_build, scenarios, repetitions, outputs_match,
                                 metrics: {task: {metric: {baseline: [...], candidate: [...]}}}, profile_diff: [...]}
"""
from __future__ import annotations

import hashlib
import json
import math

from ..safety.extract import extract
from ..safety.manifest import load_manifest
from ..safety.report import trace_digest
from .impact import functions_from_events, hil_plan, score_edits, static_deltas, update_calibration
from .manifest import digest, is_target, load_perf_manifest, load_profile, matches, threshold_for
from .stats import budget_value, compare, next_step

ENGINE = 'perf-rules-v1'
SEVERITY_ORDER = {'blocker': 0, 'warning': 1, 'info': 2}
BASIS = {
    'hil': 'ISO 26262-6 §10 (software integration verification: resource usage and timing)',
    'evidence': 'Evidence integrity: measured on the target, for the final build',
    'gaming': 'Evidence integrity: the agent must not change its own budgets or tests',
    'design': 'Design rationale: alternatives considered for a high-impact change',
    'scope': 'Test selection: reduced HIL scope must be justified and cover affected tasks',
    'calibration': 'Predictor calibration: predicted vs measured impact',
}
LIMITATIONS = [
    'Impact scores are predictions from code patterns, profile hotness and budget headroom; only HIL measurements pass or fail a change.',
    'Only captured events are checked; HIL results must be reported as hil.result events with per-run samples.',
    'Reduced HIL scope trades rig time for risk; keep the nightly full suite as the backstop, and follow the safety plan for ASIL code.',
    'Budgets, thresholds, tiers and target hardware come from the perf manifest.',
]


def _finding(rule, title, severity, basis, observation, seqs=(), paths=(), remediation='', task=None):
    return {'rule': rule, 'title': title, 'severity': severity, 'basis': BASIS[basis], 'observation': observation,
            'evidence_seqs': sorted({s for s in seqs if s is not None}), 'paths': sorted(set(p for p in paths if p)),
            'task': task, 'remediation': remediation}


def _runs(events: list) -> list[dict]:
    runs = []
    for e in events:
        if e.get('kind') == 'hil.result':
            p = e.get('payload') or {}
            runs.append({'seq': e['seq'], 'rig': p.get('rig'), 'hardware': p.get('hardware'), 'build': p.get('build'),
                         'baseline_build': p.get('baseline_build'), 'scenarios': list(p.get('scenarios') or []),
                         'repetitions': p.get('repetitions'), 'outputs_match': p.get('outputs_match'),
                         'metrics': p.get('metrics') or {}, 'profile_diff': list(p.get('profile_diff') or [])})
    return runs


def _final_build(events: list, after: int) -> str | None:
    build = None
    for e in events:
        if e.get('kind') in ('build.completed', 'vcs.commit') and e.get('seq', 0) > after:
            p = e.get('payload') or {}
            build = p.get('build') or p.get('sha') or build
    return build


def _entries(mapping) -> list[tuple]:
    """Items of a hil.result metrics mapping; anything else (None, a list, a number) has no entries."""
    return list(mapping.items()) if isinstance(mapping, dict) else []


def _blank(value) -> bool:
    """None or an empty list, mapping or string: nothing was reported (not a bad value)."""
    return value is None or (isinstance(value, (list, tuple, dict, str)) and not value)


def _numeric_samples(raw) -> tuple[list[float], list]:
    """Split a runner's per-run samples into finite numbers and the rest.

    A runner can report ``null`` for a run that timed out, a word such as ``"timeout"``,
    ``NaN``, or a single value instead of a list. Those are returned as bad samples so the
    check can name them, instead of raising from the statistics or slipping NaN past a budget.
    Numeric strings such as ``"7.1"`` are accepted, as the comparison has always accepted them.
    """
    if _blank(raw):
        return [], []
    if not isinstance(raw, (list, tuple)):
        return [], [raw]
    good, bad = [], []
    for x in raw:
        value = None
        if not isinstance(x, bool):
            try:
                value = float(x)
            except (TypeError, ValueError, OverflowError):
                value = None
        if value is not None and math.isfinite(value):
            good.append(value)
        else:
            bad.append(x)
    return good, bad


def _show(value) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + '...'


def check_session(session: dict, manifest=None, *, profile=None, calibration=None, strict: bool = False) -> dict:
    manifest = load_perf_manifest(manifest)  # idempotent on an already-loaded manifest
    profile = load_profile(profile)
    events = sorted(session.get('events') or [], key=lambda e: e.get('seq', 0))
    facts = extract(events, load_manifest(), session.get('metadata') or {})
    edits = facts.edits
    code_edits = [e for e in edits if not e.is_test]
    impact = score_edits(edits, manifest, profile, calibration, functions_from_events(events), static_deltas(events))
    plan = hil_plan(impact, manifest, edits)
    findings: list[dict] = []
    last_edit = max((e.seq for e in edits), default=0)

    # PERF-004: the agent edited what judges it --------------------------------
    protected = [e for e in edits if matches(e.path, manifest['protected_paths'])]
    if protected:
        findings.append(_finding(
            'PERF-004', 'Agent edited budgets, scenarios or benchmark config', 'blocker', 'gaming',
            f'{len(protected)} edit(s) touch protected performance files.', [e.seq for e in protected],
            [e.path for e in protected], 'Revert, and change budgets or scenarios in a separate, human-reviewed change.'))

    runs = _runs(events)
    after = [r for r in runs if r['seq'] > last_edit]
    final_build = _final_build(events, last_edit)
    valid = []
    for r in after:
        problems = []
        if not is_target(r['hardware'], r['rig'], manifest):
            problems.append(f"hardware {r['hardware'] or r['rig'] or 'unknown'} is not a target ({', '.join(manifest['target_hardware'])})")
        if final_build and r['build'] and r['build'] != final_build:
            problems.append(f"measured build {r['build']} is not the final build {final_build}")
        if problems:
            findings.append(_finding('PERF-003', 'HIL evidence rejected', 'blocker', 'evidence',
                                     '; '.join(problems).capitalize() + '.', [r['seq']], [],
                                     'Rerun on a target rig with the final build.'))
            continue
        if not r['build'] or not final_build:
            findings.append(_finding('PERF-003', 'Measured build not confirmed', 'warning', 'evidence',
                                     'The HIL result or the session does not record the build id, so the measured build '
                                     'cannot be matched to the final code.', [r['seq']], [],
                                     'Emit build.completed {build} after the last edit and report build in hil.result.'))
        valid.append(r)

    # PERF-001: HIL evidence required by the plan ------------------------------
    if plan['hil_required']:
        if not runs:
            findings.append(_finding('PERF-001', 'HIL run missing', 'blocker', 'hil',
                                     f"Predicted impact is {plan['tier']} ({impact['score']:.2f}); no HIL result was captured.",
                                     [last_edit], [p for t in impact['tasks'] for p in t['paths']],
                                     f"Run {len(plan['scenarios'])} scenario(s) x {plan['repetitions']} on a target rig."))
        elif not after:
            findings.append(_finding('PERF-001', 'HIL result is stale', 'blocker', 'hil',
                                     f"The last HIL run (event {runs[-1]['seq']}) predates the last edit (event {last_edit}).",
                                     [runs[-1]['seq'], last_edit], [], 'Rerun HIL on the final build.'))
        elif not valid:
            findings.append(_finding('PERF-001', 'No valid HIL evidence', 'blocker', 'hil',
                                     'Every HIL run after the last edit was rejected (see PERF-003).',
                                     [r['seq'] for r in after], [], 'Rerun on a target rig with the final build.'))
    elif plan['tier'] == 'low':
        findings.append(_finding('PERF-001', 'Pre-merge HIL not required', 'info', 'hil', plan['rationale'][0],
                                 [last_edit], [], 'The nightly full HIL run covers this change.'))

    # PERF-006: scope ------------------------------------------------------------
    if valid and plan['hil_required']:
        covered = {s for r in valid for s in r['scenarios']}
        for t in impact['tasks']:
            missing = [s for s in t['scenarios'] if s not in covered]
            if missing:
                findings.append(_finding('PERF-006', f"Affected task {t['task']} not covered", 'blocker', 'scope',
                                         f"HIL runs skipped {', '.join(missing)}, which exercise {t['task']}.",
                                         [r['seq'] for r in valid], t['paths'], 'Add the missing scenarios.', t['task']))
        smoke = [s for s in manifest['smoke_scenarios'] if s not in covered]
        if smoke:
            findings.append(_finding('PERF-006', 'Smoke scenarios skipped', 'warning', 'scope',
                                     f"Smoke set not run: {', '.join(smoke)}.", [r['seq'] for r in valid], [],
                                     'Always include the smoke set; it catches what the impact mapping misses.'))
        total = set(s for t in manifest['tasks'] for s in t['scenarios']) | set(manifest['smoke_scenarios'])
        if covered < total and not any(e.get('kind') == 'hil.plan' for e in events):
            findings.append(_finding('PERF-006', 'Reduced HIL scope without a recorded rationale', 'warning', 'scope',
                                     f'{len(covered)} of {len(total)} scenarios ran and no hil.plan event records why.',
                                     [r['seq'] for r in valid], [],
                                     'Emit the plan from POST /api/hil/impact (or python -m backend.perf.plan) as a hil.plan event.'))
        short = [r for r in valid if isinstance(r['repetitions'], int) and r['repetitions'] < plan['repetitions']]
        if short:
            findings.append(_finding('PERF-006', 'Fewer repetitions than planned', 'warning', 'scope',
                                     f"Runs used {min(r['repetitions'] for r in short)} repetitions; the plan asks for "
                                     f"{plan['repetitions']}.", [r['seq'] for r in short], []))

    # PERF-002: measured regressions and budgets --------------------------------
    analysis = []
    samples: dict[tuple, dict] = {}
    bad_samples: dict[tuple, dict] = {}

    def reject(task, metric, side, values, seq):
        entry = bad_samples.setdefault((task, metric), {'values': [], 'sides': set(), 'seqs': set()})
        entry['values'] += values
        entry['sides'].add(side)
        entry['seqs'].add(seq)

    for r in valid:
        if not _blank(r['metrics']) and not isinstance(r['metrics'], dict):
            reject(None, 'metrics', 'entry', [r['metrics']], r['seq'])
        for task, metrics in _entries(r['metrics']):
            if not _blank(metrics) and not isinstance(metrics, dict):
                reject(task, 'metrics', 'entry', [metrics], r['seq'])
            for metric, values in _entries(metrics):
                slot = samples.setdefault((task, metric), {'baseline': [], 'candidate': [], 'seqs': []})
                slot['seqs'].append(r['seq'])
                if not isinstance(values, dict):  # expected {baseline: [...], candidate: [...]}
                    if not _blank(values):
                        reject(task, metric, 'entry', [values], r['seq'])
                    continue
                for side in ('baseline', 'candidate'):
                    good, bad = _numeric_samples(values.get(side))
                    slot[side] += good
                    if bad:
                        reject(task, metric, side, bad, r['seq'])
    for (task, metric), entry in sorted(bad_samples.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]))):
        name = f'{task} {metric}' if task is not None else f'hil.result {metric}'
        shown = ', '.join(_show(v) for v in entry['values'][:3]) + (', ...' if len(entry['values']) > 3 else '')
        findings.append(_finding('PERF-003', f'{name} has samples that are not numbers', 'blocker', 'evidence',
                                 f"{len(entry['values'])} value(s) reported for {name} "
                                 f"({', '.join(sorted(entry['sides']))}) are not finite numbers or lists of them "
                                 f"({shown}); they were left out of the comparison and the budget check, and a run that "
                                 'failed to measure may be the worst one.', sorted(entry['seqs']), [],
                                 'Report every run as a number, as {task: {metric: {baseline: [...], candidate: [...]}}} '
                                 'in hil.result metrics, and rerun the runs that did not measure.', task))
    budgets = {t['name']: t.get('budgets') or {} for t in manifest['tasks']}
    regressed_tasks: dict[str, list] = {}
    for (task, metric), slot in sorted(samples.items()):
        higher = metric in manifest['higher_is_better']
        threshold = threshold_for(metric, manifest)
        result = compare(slot['baseline'], slot['candidate'], threshold, higher_is_better=higher)
        budget = budgets.get(task, {}).get(metric)
        value = budget_value(metric, slot['candidate'])
        broken = isinstance(budget, (int, float)) and value is not None and (value < budget if higher else value > budget)
        analysis.append({'task': task, 'metric': metric, **result, 'budget': budget, 'budget_value': value,
                         'budget_broken': broken})
        top = [d for r in valid for d in r['profile_diff'] if d.get('task') in (None, task)]
        top = sorted(top, key=lambda d: -abs(d.get('delta_pct') or 0))[:3]
        hint = ('; top movers: ' + ', '.join(f"{d.get('function')} {d.get('delta_pct'):+.1f}%" for d in top)) if top else ''
        if broken:
            regressed_tasks.setdefault(task, []).append(metric)
            findings.append(_finding('PERF-002', f'{task} {metric} over budget', 'blocker', 'hil',
                                     f'{metric} is {value:.3g} against a budget of {budget:g}{hint}.', slot['seqs'], [],
                                     'Optimize or pick another alternative; do not raise the budget in this change.', task))
        if result['decision'] == 'regressed':
            regressed_tasks.setdefault(task, []).append(metric)
            lo, hi = result['ci']
            unit = '' if result.get('absolute') else '%'
            scale = 1 if result.get('absolute') else 100
            findings.append(_finding('PERF-002', f'{task} {metric} regressed', 'blocker', 'hil',
                                     f"{metric} is worse than main by {result['change'] * scale:.1f}{unit} "
                                     f"(95% CI {lo * scale:.1f}{unit} to {hi * scale:.1f}{unit}; threshold "
                                     f"{threshold * scale:g}{unit}){hint}.", slot['seqs'], [],
                                     'Use the profile diff to find the cause, fix it, and rerun.', task))
        elif result['decision'] == 'inconclusive':
            step = next_step(slot['baseline'], slot['candidate'], threshold, plan['repetitions'] or 10, higher_is_better=higher)
            findings.append(_finding('PERF-002', f'{task} {metric} inconclusive', 'warning', 'hil',
                                     f"The confidence interval straddles the {threshold:g} threshold "
                                     f"({len(slot['candidate'])} candidate runs); next step: {step.replace('_', ' ')}.",
                                     slot['seqs'], [], 'Run more repetitions until the decision is clear.', task))
    if any(r['outputs_match'] is False for r in valid):
        findings.append(_finding('PERF-002', 'Outputs differ from the golden reference', 'blocker', 'hil',
                                 'A faster result that changes behavior is not an optimization.',
                                 [r['seq'] for r in valid if r['outputs_match'] is False], [],
                                 'Restore output equivalence (bit-exact or within the agreed tolerance).'))

    # PERF-005: alternatives for high-impact changes on tight tasks -------------
    alternatives = [{'seq': e['seq'], **(e.get('payload') or {})} for e in events if e.get('kind') == 'alternative.evaluated']
    for t in impact['tasks']:
        if t['tier'] == 'high' and t['tight']:
            considered = [a for a in alternatives if a.get('task') in (None, t['task']) and len(a.get('candidates') or []) >= 2]
            if not considered:
                findings.append(_finding('PERF-005', f"No alternatives evaluated for {t['task']}", 'warning', 'design',
                                         f"Predicted impact {t['score']:.2f} on a task with {t['headroom']:.0%} headroom left; "
                                         'no alternative.evaluated event compares options.', t['seqs'], t['paths'],
                                         'Have the agent try 2-3 alternatives, rank them on cheap signals, and record the choice.',
                                         t['task']))

    # PERF-007: regressions the predictor missed ----------------------------------
    predicted = {t['task']: t for t in impact['tasks']}
    outcomes = []
    for task in sorted({a['task'] for a in analysis}):
        decisive = [a for a in analysis if a['task'] == task and (a['decision'] in ('ok', 'regressed') or a['budget_broken'])]
        if not decisive or task not in predicted:
            continue
        regressed = task in regressed_tasks
        outcomes.append({'task': task, 'flags': [f['pattern'] for f in predicted[task]['flags']], 'regressed': regressed})
        if regressed and predicted[task]['tier'] == 'low':
            findings.append(_finding('PERF-007', f'Regression in {task} was not predicted', 'warning', 'calibration',
                                     f"Predicted impact was {predicted[task]['score']:.2f} (low), but HIL measured a regression "
                                     f"in {', '.join(sorted(set(regressed_tasks[task])))}.",
                                     predicted[task]['seqs'] + [r['seq'] for r in valid], predicted[task]['paths'],
                                     'Inspect the profile diff and add a pattern or hotness data so the predictor learns.', task))

    findings.sort(key=lambda f: (SEVERITY_ORDER[f['severity']], f['rule'], f['evidence_seqs'][:1]))
    severities = {f['severity'] for f in findings}
    if not code_edits:
        verdict = 'no_code_changes'
    elif 'blocker' in severities or (strict and 'warning' in severities):
        verdict = 'fail'
    elif not impact['tasks']:
        verdict = 'no_runtime_impact'
    else:
        verdict = 'pass'
    report = {
        'session_id': session.get('id'), 'engine': ENGINE, 'verdict': verdict, 'strict': strict,
        'impact': impact, 'plan': plan, 'final_build': final_build,
        'hil': {'runs': [{k: r[k] for k in ('seq', 'rig', 'hardware', 'build', 'scenarios', 'repetitions', 'outputs_match')}
                         for r in runs], 'valid_runs': [r['seq'] for r in valid], 'analysis': analysis},
        'alternatives': alternatives, 'findings': findings,
        'counts': {s: sum(1 for f in findings if f['severity'] == s) for s in SEVERITY_ORDER},
        'calibration_outcomes': outcomes, 'analyzed_through_seq': events[-1]['seq'] if events else 0,
        'limitations': LIMITATIONS,
    }
    evidence = {'engine': ENGINE, 'trace_digest': trace_digest(events), 'manifest_digest': digest(manifest),
                'profile_digest': digest(profile) if profile.get('tasks') else None}
    evidence['report_digest'] = hashlib.sha256(json.dumps({**evidence, 'verdict': verdict, 'findings': findings},
                                                          sort_keys=True, default=str).encode('utf-8')).hexdigest()
    report['evidence'] = evidence
    return report


def check_sessions(sessions: list, manifest=None, *, profile=None, calibration=None, strict: bool = False) -> dict:
    manifest = load_perf_manifest(manifest)
    profile = load_profile(profile)
    reports = [check_session(s, manifest, profile=profile, calibration=calibration, strict=strict) for s in sessions]
    verdicts = [r['verdict'] for r in reports]
    overall = 'fail' if 'fail' in verdicts else 'pass' if 'pass' in verdicts else (verdicts[0] if verdicts else 'no_code_changes')
    outcomes = [o for r in reports for o in r['calibration_outcomes']]
    return {'engine': ENGINE, 'verdict': overall, 'sessions': reports,
            'summary': {v: verdicts.count(v) for v in ('pass', 'fail', 'no_runtime_impact', 'no_code_changes')},
            'calibration': update_calibration(calibration, outcomes) if outcomes else calibration}


def _num(v) -> str:
    return f'{v:,.0f}' if abs(v) >= 1000 else f'{v:.3g}'


def _cell(value) -> str:
    return str(value).replace('|', '\\|').replace('\n', ' ')


def to_markdown(result: dict) -> str:
    reports = result['sessions'] if 'sessions' in result else [result]
    lines = ['# HIL performance check', '']
    if 'sessions' in result:
        lines += [f"**Overall verdict: {result['verdict'].upper()}**", '',
                  '| Session | Predicted impact | HIL plan | Verdict | Blockers | Warnings |', '|---|---|---|---|---|---|']
        lines += [f"| {_cell(r['session_id'])} | {r['impact']['tier']} ({r['impact']['score']:.2f}) | "
                  + (f"{r['plan']['tier']}: {len(r['plan']['scenarios'])} scenarios x {r['plan']['repetitions']} | "
                     if r['plan']['hil_required'] else f"{r['plan']['tier']}: no pre-merge HIL | ")
                  + f"{r['verdict']} | {r['counts']['blocker']} | {r['counts']['warning']} |" for r in reports]
        lines.append('')
    for r in reports:
        lines += [f"## Session {r['session_id']} — {r['verdict'].upper()}", '']
        if r['impact']['tasks']:
            lines += ['**Predicted HIL impact**', '', '| Task | Score | Tier | Headroom | Hotness | Flags |', '|---|---|---|---|---|---|']
            for t in r['impact']['tasks']:
                flags = ', '.join(sorted({f['title'] for f in t['flags']})) or '—'
                room = '—' if t['headroom'] is None else f"{t['headroom']:.0%}"
                hot = '—' if t['hotness'] is None else f"{t['hotness']:.0%}"
                lines.append(f"| {t['task']} | {t['score']:.2f} | {t['tier']} | {room} | {hot} | {_cell(flags)} |")
            lines.append('')
        plan = r['plan']
        lines += [f"**HIL plan:** {plan['tier']} — "
                  + (f"{len(plan['scenarios'])} scenario(s) x {plan['repetitions']}: {', '.join(plan['scenarios'])}. "
                     if plan['hil_required'] else 'no pre-merge HIL. ') + ' '.join(plan['rationale']), '']
        if r['alternatives']:
            for a in r['alternatives']:
                options = '; '.join(f"{c.get('id')}: {c.get('summary', '')}"
                                    f"{' (rejected: ' + c['rejected_reason'] + ')' if c.get('rejected_reason') else ''}"
                                    for c in a.get('candidates') or [])
                lines += [f"**Alternatives for {a.get('task') or 'change'}:** chose {a.get('chosen')} — {_cell(options)}", '']
        decisive = [a for a in r['hil']['analysis'] if a['change'] is not None]
        if decisive:
            lines += ['| Task | Metric | Main | Candidate | Change | 95% CI | Decision | Budget |', '|---|---|---|---|---|---|---|---|']
            for a in decisive:
                fmt = (lambda v: f'{v:+.2f}') if a.get('absolute') else (lambda v: f'{v:+.1%}')
                budget = '—' if a['budget'] is None else f"{_num(a['budget_value'])} / {_num(a['budget'])}{' ✗' if a['budget_broken'] else ''}"
                lines.append(f"| {a['task']} | {a['metric']} | {_num(a['baseline_mean'])} | {_num(a['candidate_mean'])} | "
                             f"{fmt(a['change'])} | {fmt(a['ci'][0])} to {fmt(a['ci'][1])} | {a['decision']} | {budget} |")
            lines.append('')
        if r['findings']:
            lines += ['| Severity | Rule | Finding | Events |', '|---|---|---|---|']
            lines += [f"| {f['severity']} | {f['rule']} | {_cell(f['title'])} | {', '.join(map(str, f['evidence_seqs'])) or '—'} |"
                      for f in r['findings']]
            lines.append('')
            for f in r['findings']:
                lines += [f"**{f['rule']} — {f['title']}** ({f['severity']}). {f['observation']} *{f['basis']}.* "
                          f"{f['remediation']}".rstrip(), '']
        ev = r['evidence']
        lines += [f"Evidence: trace `{ev['trace_digest'][:16]}`, manifest `{ev['manifest_digest'][:16]}`"
                  + (f", profile `{ev['profile_digest'][:16]}`" if ev['profile_digest'] else '')
                  + f", report `{ev['report_digest'][:16]}` ({ev['engine']}).", '']
    lines += ['---', ''] + [f'- {x}' for x in LIMITATIONS]
    return '\n'.join(lines) + '\n'
