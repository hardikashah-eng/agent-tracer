"""The agent HIL loop: decide, build, submit, wait, evaluate, record, summarize.

Exit codes used by the CLI, hooks and MCP tools:
  0  pass, or HIL not required
  1  the change failed on HIL (regression, broken budget, outputs differ, test crash)
  2  configuration or input error
  3  rig budget exhausted or the farm refused the job
  4  the target build failed
  5  pending: still running, timed out, cancelled, or rig failures after retries
"""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import time

from ..perf.check import check_session
from ..perf.impact import update_calibration
from ..perf.manifest import load_perf_manifest, load_profile
from ..perf.plan import score_diff
from ..perf.suggest import record_remedy, suggest_for_diff, top_line
from .config import HilError, Project, State
from .recorder import Recorder
from .runners import MockRunner, make_runner
from .workspace import snapshot

PENDING = ('submitted', 'queued', 'running')
SIGNATURE = re.compile(r'^[A-Za-z_][\w\s\*&:<>,~]*?\b([A-Za-z_]\w*)\s*\([^;]*$')


def _inputs(project: Project):
    cfg = project.config
    try:
        manifest = load_perf_manifest(project.path(cfg['perf_manifest']))
        profile = load_profile(project.path(cfg.get('profile')))
    except (OSError, ValueError) as exc:
        raise HilError(f'Cannot read perf manifest or profile: {exc}', 2) from exc
    cal_path = project.path(cfg.get('calibration'))
    calibration = json.loads(cal_path.read_text(encoding='utf-8')) if cal_path and cal_path.exists() else None
    return manifest, profile, calibration


def check(project: Project) -> dict:
    """Score the working tree against the base and plan HIL scope. No rig time is used."""
    manifest, profile, calibration = _inputs(project)
    snap = snapshot(project.root, project.config['base_ref'])
    scored = score_diff(snap['diff'], manifest, profile, calibration)
    return {'build_id': snap['build_id'], 'head': snap['head'], 'base': snap['base'], 'diff': snap['diff'], **scored}


def _key(build: str, plan: dict) -> str:
    raw = json.dumps([build, sorted(plan['scenarios']), plan['repetitions']])
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:16]


def _record_plan(rec: Recorder, data: dict, info: dict) -> None:
    key = _key(info['build_id'], info['plan'])
    if data.get('last_plan_key') != key:
        rec.emit('hil.plan', 'hil-loop', {**info['plan'], 'build': info['build_id'], 'impact_score': info['impact']['score']})
        data['last_plan_key'] = key


def _build(project: Project, info: dict, rec: Recorder) -> str | None:
    cfg = project.config.get('build') or {}
    artifact = (cfg.get('artifact') or '').replace('$HIL_BUILD_ID', info['build_id']) or None
    if cfg.get('command'):
        import os
        env = {**os.environ, 'HIL_BUILD_ID': info['build_id']}
        try:
            proc = subprocess.run(cfg['command'], shell=True, cwd=project.root, env=env, capture_output=True, text=True,
                                  timeout=cfg.get('timeout_seconds', 3600))
        except subprocess.TimeoutExpired as exc:
            raise HilError(f"Target build timed out after {exc.timeout}s: {cfg['command']}", 4) from exc
        if proc.returncode != 0:
            tail = '\n'.join((proc.stdout + proc.stderr).strip().splitlines()[-15:])
            raise HilError(f"Target build failed ({proc.returncode}): {cfg['command']}\n{tail}", 4)
    rec.emit('build.completed', 'hil-loop', {'build': info['build_id'], 'artifact': artifact, 'head': info['head']})
    return artifact


def run(project: Project, *, background: bool = False, force: bool = False, timeout_minutes: float | None = None,
        poll_seconds: float | None = None, sleep=time.sleep) -> dict:
    """Run HIL if the change needs it. Reuses a finished result for the same build and scope."""
    state = State(project)
    data = state.load()
    rec = Recorder(project, state)
    info = check(project)
    _record_plan(rec, data, info)
    plan = info['plan']
    passed = [j for j in data['jobs'].values() if j['build'] == info['build_id'] and j['status'] == 'done'
              and j['verdict'] == 'pass' and not force]
    if passed:  # this exact content already passed HIL, even if a recalibrated plan would now ask for less
        state.save(data)
        return _outcome('pass', 0, info, job=passed[-1], reused=True, rec=rec)
    if not plan['hil_required']:
        state.save(data)
        return _outcome('not_required', 0, info, rec=rec)
    key = _key(info['build_id'], plan)
    cached = data['cache'].get(key)
    if cached and not force and cached in data['jobs']:
        job = data['jobs'][cached]
        if job['status'] == 'done':
            state.save(data)
            return _outcome('pass' if job['verdict'] == 'pass' else 'fail', 0 if job['verdict'] == 'pass' else 1, info,
                            job=job, reused=True, rec=rec)
        if job['status'] in PENDING:
            state.save(data)
            if background:
                return _outcome('submitted', 0, info, job=job, rec=rec)
            return wait(project, cached, timeout_minutes=timeout_minutes, poll_seconds=poll_seconds, sleep=sleep)
    budget = (project.config.get('budget') or {}).get('jobs_per_session')
    if budget is not None and data['jobs_used'] >= budget:
        state.save(data)
        raise HilError(f'Rig budget used up ({data["jobs_used"]}/{budget} jobs). Batch changes, rely on the simulator, '
                       'or ask a person to raise budget.jobs_per_session.', 3)
    artifact = _build(project, info, rec)
    runner = make_runner(project)
    request = {'build': info['build_id'], 'artifact': artifact, 'scenarios': plan['scenarios'],
               'repetitions': plan['repetitions'], 'baseline': project.config.get('baseline_build'),
               'early_stop': True, 'priority': project.config.get('priority', 'interactive')}
    if isinstance(runner, MockRunner):
        request['mock_flags'] = {t['task']: [f['pattern'] for f in t['flags']] for t in info['impact']['tasks']}
    job_id = runner.submit(request)
    data['jobs'][job_id] = {'job_id': job_id, 'key': key, 'build': info['build_id'], 'status': 'submitted', 'attempts': 1,
                            'request': request, 'plan': plan, 'diff': info['diff'], 'submitted_at': time.time()}
    data['cache'][key] = job_id
    data['jobs_used'] += 1
    state.save(data)
    if background:
        return _outcome('submitted', 0, info, job=data['jobs'][job_id], rec=rec)
    return wait(project, job_id, timeout_minutes=timeout_minutes, poll_seconds=poll_seconds, sleep=sleep)


def _latest_pending(data: dict) -> str | None:
    pending = [j for j in data['jobs'].values() if j['status'] in PENDING]
    return max(pending, key=lambda j: j['submitted_at'])['job_id'] if pending else None


def poll(project: Project, job_id: str | None = None) -> dict:
    """Check a job once, without waiting. Finishes and records it if the farm reports it done."""
    return wait(project, job_id, timeout_minutes=0, sleep=lambda _: None)


def wait(project: Project, job_id: str | None = None, *, timeout_minutes: float | None = None,
         poll_seconds: float | None = None, sleep=time.sleep) -> dict:
    state = State(project)
    data = state.load()
    rec = Recorder(project, state)
    job_id = job_id or _latest_pending(data)
    if not job_id or job_id not in data['jobs']:
        raise HilError('No HIL job to wait for. Run `hil run` first.' if not job_id else f'Unknown job {job_id}', 2)
    job = data['jobs'][job_id]
    if job['status'] not in PENDING:
        return _outcome_for_job(job, rec)
    runner = make_runner(project)
    timeout = project.config['timeout_minutes'] if timeout_minutes is None else timeout_minutes
    interval = project.config['poll_seconds'] if poll_seconds is None else poll_seconds
    deadline = time.time() + timeout * 60
    retries = project.config.get('retries', 2)
    notes = []
    while True:
        try:
            st = runner.status(job['job_id'] if 'current' not in job else job['current'])
        except HilError as exc:
            if exc.code != 5:
                raise
            notes.append(str(exc))
            st = {'status': job['status']}
        status = st.get('status')
        if status == 'done':
            _finish(project, state, data, job, st['result'], rec)
            return _outcome_for_job(job, rec, notes=notes)
        if status == 'failed' and st.get('infra_error') and job['attempts'] <= retries:
            notes.append(f"Rig failure ({st.get('error')}); retrying on another rig (attempt {job['attempts'] + 1}).")
            job['current'] = runner.submit(job['request'])
            job['attempts'] += 1
            job.setdefault('history', []).append(st.get('error'))
        elif status == 'failed':
            job['status'] = 'infra_failed' if st.get('infra_error') else 'failed'
            job['error'] = st.get('error')
            state.save(data)
            code, label = (5, 'infra_failed') if st.get('infra_error') else (1, 'failed')
            return _outcome(label, code, None, job=job, rec=rec, notes=notes)
        elif status == 'cancelled':
            job['status'] = 'cancelled'
            state.save(data)
            return _outcome('cancelled', 5, None, job=job, rec=rec, notes=notes)
        else:
            job['status'] = status if status in PENDING else job['status']
        state.save(data)
        if time.time() >= deadline:
            return _outcome('pending', 5, None, job=job, rec=rec, notes=notes)
        sleep(interval)


def _finish(project: Project, state: State, data: dict, job: dict, result: dict, rec: Recorder) -> None:
    jd = state.job_dir(job['job_id'])
    (jd / 'result.json').write_text(json.dumps(result, indent=2), encoding='utf-8')
    movers = sorted(result.get('profile_diff') or [], key=lambda d: -abs(d.get('delta_pct') or 0))
    (jd / 'profile.txt').write_text(
        '\n'.join(f"{d.get('task', '-')}\t{d.get('function')}\t{d.get('delta_pct'):+.1f}%" for d in movers) + '\n',
        encoding='utf-8')
    rec.emit('hil.result', 'hil-loop', result)
    manifest, profile, calibration = _inputs(project)
    events = [{'kind': 'agent.start', 'name': 'hil-loop', 'payload': {}},
              {'kind': 'file.edit', 'name': 'diff', 'payload': {'diff': job['diff']}},
              {'kind': 'build.completed', 'name': 'hil-loop', 'payload': {'build': job['build']}},
              {'kind': 'hil.plan', 'name': 'hil-loop', 'payload': job['plan']},
              {'kind': 'hil.result', 'name': 'hil-loop', 'payload': result}]
    for i, e in enumerate(events, 1):
        e['seq'] = i
    report = check_session({'id': job['job_id'], 'events': events}, manifest, profile=profile, calibration=calibration)
    job['status'] = 'done'
    job['verdict'] = 'pass' if report['verdict'] in ('pass', 'no_runtime_impact', 'no_code_changes') else 'fail'
    job['findings'] = [f for f in report['findings'] if f['severity'] in ('blocker', 'warning')]
    job['analysis'] = report['hil']['analysis']
    job['rig'] = result.get('rig')
    job['profile_diff'] = list(result.get('profile_diff') or [])
    job['finished_at'] = time.time()
    if job['verdict'] == 'fail':
        job['suggestion'] = top_line(suggest_for_diff(job['diff'], manifest, profile, calibration,
                                                      result.get('profile_diff'), enclosing_functions(project, job['diff'])))
    cal = update_calibration(calibration, report['calibration_outcomes']) if report['calibration_outcomes'] else calibration
    regressed = {o['task']: o['regressed'] for o in report['calibration_outcomes']}
    for applied in data.get('applied_remedies', []):
        decided = [t for t in applied['tasks'] if t in regressed]
        if applied['resolved'] or not decided:
            continue
        applied['resolved'] = True
        applied['confirmed'] = not any(regressed[t] for t in decided)
        if applied['confirmed']:
            cal = record_remedy(cal, applied['remedy'], confirmed=True)
    cal_path = project.path(project.config.get('calibration'))
    if cal_path and project.config.get('update_calibration', True) and cal and cal != calibration:
        cal_path.parent.mkdir(parents=True, exist_ok=True)
        cal_path.write_text(json.dumps(cal, indent=2), encoding='utf-8')
    state.save(data)


def status(project: Project, job_id: str | None = None) -> dict:
    data = State(project).load()
    if job_id:
        if job_id not in data['jobs']:
            raise HilError(f'Unknown job {job_id}', 2)
        return poll(project, job_id)
    for jid in [j for j, v in data['jobs'].items() if v['status'] in PENDING]:
        poll(project, jid)
    data = State(project).load()
    jobs = sorted(data['jobs'].values(), key=lambda j: j['submitted_at'], reverse=True)
    return {'status': 'ok', 'code': 0, 'jobs_used': data['jobs_used'],
            'budget': (project.config.get('budget') or {}).get('jobs_per_session'),
            'jobs': [{k: j.get(k) for k in ('job_id', 'build', 'status', 'verdict', 'attempts', 'rig')} for j in jobs],
            'summary': '\n'.join(f"{j['job_id']}  {j['build']}  {j['status']}{'  ' + j['verdict'] if j.get('verdict') else ''}"
                                 for j in jobs) or 'No HIL jobs yet.'}


def cancel(project: Project, job_id: str) -> dict:
    state = State(project)
    data = state.load()
    job = data['jobs'].get(job_id)
    if not job:
        raise HilError(f'Unknown job {job_id}', 2)
    ok = make_runner(project).cancel(job.get('current', job_id))
    if ok:
        job['status'] = 'cancelled'
        state.save(data)
    return {'status': 'cancelled' if ok else 'not_cancelled', 'code': 0 if ok else 5, 'job_id': job_id,
            'summary': f'Cancelled {job_id}.' if ok else f'The farm did not cancel {job_id}.'}


def gate(project: Project) -> dict:
    """Is the current change cleared for finishing or pushing? Used by the hooks."""
    info = check(project)
    plan = info['plan']
    data = State(project).load()
    passed = [j for j in data['jobs'].values() if j['build'] == info['build_id'] and j['status'] == 'done' and j['verdict'] == 'pass']
    if passed:
        return {'satisfied': True, 'reason': f"HIL passed for {info['build_id']} ({passed[-1]['job_id']}).", 'plan': plan,
                'build': info['build_id']}
    if not plan['hil_required']:
        return {'satisfied': True, 'reason': f"HIL not required ({plan['tier']}).", 'plan': plan, 'build': info['build_id']}
    jobs = [j for j in data['jobs'].values() if j['build'] == info['build_id'] and set(plan['scenarios']) <= set(j['plan']['scenarios'])]
    done = [j for j in jobs if j['status'] == 'done']
    if any(j['verdict'] == 'pass' for j in done):
        return {'satisfied': True, 'reason': f"HIL passed for {info['build_id']}.", 'plan': plan, 'build': info['build_id']}
    if done:
        worst = [f"{f['rule']} {f['title']}" for f in done[-1]['findings'] if f['severity'] == 'blocker']
        return {'satisfied': False, 'plan': plan, 'build': info['build_id'],
                'reason': f"HIL failed for {info['build_id']}: {'; '.join(worst) or 'see the report'}. Fix the cause "
                          f"(profile diff in .hil/jobs/{done[-1]['job_id']}/profile.txt) and run `hil run` again."}
    pending = [j for j in jobs if j['status'] in PENDING]
    if pending:
        return {'satisfied': False, 'plan': plan, 'build': info['build_id'], 'pending': pending[-1]['job_id'],
                'reason': f"HIL job {pending[-1]['job_id']} is still running for this build. Run `hil wait`."}
    return {'satisfied': False, 'plan': plan, 'build': info['build_id'],
            'reason': f"This change needs HIL ({plan['tier']}: {len(plan['scenarios'])} scenarios x {plan['repetitions']}) "
                      f"and there is no result for build {info['build_id']}. Run `hil run`."}


def _outcome_for_job(job: dict, rec: Recorder, notes=None) -> dict:
    if job['status'] == 'done':
        return _outcome('pass' if job['verdict'] == 'pass' else 'fail', 0 if job['verdict'] == 'pass' else 1, None,
                        job=job, rec=rec, notes=notes)
    code = {'failed': 1, 'infra_failed': 5, 'cancelled': 5}.get(job['status'], 5)
    return _outcome(job['status'], code, None, job=job, rec=rec, notes=notes)


def _outcome(status: str, code: int, info: dict | None, *, job: dict | None = None, reused: bool = False,
             rec: Recorder | None = None, notes=None) -> dict:
    out = {'status': status, 'code': code, 'reused': reused, 'notes': list(notes or []) + (rec.warnings if rec else [])}
    if info:
        out.update({'build': info['build_id'], 'impact': {'score': info['impact']['score'], 'tier': info['impact']['tier']},
                    'plan': info['plan']})
    if job:
        out.update({'job_id': job['job_id'], 'build': job['build'], 'plan': job.get('plan', out.get('plan')),
                    'analysis': job.get('analysis'), 'findings': job.get('findings'), 'rig': job.get('rig'),
                    'job_status': job['status'], 'error': job.get('error'), 'attempts': job.get('attempts'),
                    'suggestion': job.get('suggestion')})
    out['summary'] = summarize(out, info)
    return out


def summarize(out: dict, info: dict | None = None) -> str:
    s, build = out['status'], out.get('build')
    plan = out.get('plan') or {}
    lines = []
    if s == 'not_required':
        tasks = ', '.join(f"{t['task']} {t['score']:.2f}" for t in info['impact']['tasks']) or 'no runtime task affected'
        lines.append(f"HIL not required for {build}: predicted impact {info['impact']['tier']} ({tasks}). "
                     'The nightly full suite covers it.')
    elif s == 'submitted':
        lines.append(f"HIL job {out['job_id']} submitted for {build}: {len(plan.get('scenarios', []))} scenarios x "
                     f"{plan.get('repetitions')} ({plan.get('tier')}). Keep working; run `hil wait {out['job_id']}` "
                     'or `hil status` later.')
    elif s in ('pass', 'fail'):
        head = 'HIL PASS' if s == 'pass' else 'HIL FAIL'
        lines.append(f"{head} for {build} on {out.get('rig') or 'the target'} ({len(plan.get('scenarios', []))} scenarios "
                     f"x {plan.get('repetitions')}){' — reused cached result' if out['reused'] else ''}.")
        for a in out.get('analysis') or []:
            if a.get('change') is None:
                continue
            change = f"{a['change']:+.2f}" if a.get('absolute') else f"{a['change']:+.1%}"
            ci = '' if not a.get('ci') else (f" (CI {a['ci'][0]:+.2f} to {a['ci'][1]:+.2f})" if a.get('absolute')
                                              else f" (CI {a['ci'][0]:+.1%} to {a['ci'][1]:+.1%})")
            mark = 'over budget' if a.get('budget_broken') else a['decision']
            lines.append(f"- {a['task']} {a['metric']}: {change}{ci} — {mark}")
        for f in out.get('findings') or []:
            lines.append(f"- {f['severity'].upper()} {f['rule']}: {f['title']}. {f['observation']}")
        if s == 'fail' and out.get('suggestion'):
            lines.append(out['suggestion'])
        if s == 'fail':
            lines.append(f"Next: read .hil/jobs/{out['job_id']}/profile.txt, fix the top mover or compare alternatives "
                         'with `hil check`, then `hil run` again. Do not edit budgets or scenario files.')
    elif s == 'pending':
        lines.append(f"HIL job {out['job_id']} is still {out.get('job_status')} — not finished before the wait timed out. "
                     f"Run `hil wait {out['job_id']}` later. The change is not cleared yet.")
    elif s == 'infra_failed':
        lines.append(f"HIL job {out['job_id']} failed on the rig after {out.get('attempts')} attempt(s) ({out.get('error')}). "
                     'This is not a verdict on the code. '
                     'Tell a person the farm needs attention; the change stays uncleared.')
    elif s == 'failed':
        lines.append(f"HIL job {out['job_id']} failed: {out.get('error') or 'the target run crashed or errored'}. "
                     'Treat it as a failure of the change.')
    elif s == 'cancelled':
        lines.append(f"HIL job {out['job_id']} was cancelled; the change is not cleared.")
    lines += [f'Note: {n}' for n in out.get('notes') or []]
    return '\n'.join(lines)


def _latest_profile_diff(data: dict, build: str) -> list:
    done = [j for j in data['jobs'].values() if j['status'] == 'done']
    same = [j for j in done if j['build'] == build]
    pick = (same or [j for j in done if j['verdict'] == 'fail'] or [None])[-1]
    return (pick or {}).get('profile_diff') or []


def suggest(project: Project, *, llm: bool = False, client=None, top: int = 2, max_patches: int = 2,
            applied: str | None = None) -> dict:
    """Ranked remedies for the current change, optionally with verified LLM patches."""
    from .patcher import propose, verified, verify, write_patches
    state = State(project)
    data = state.load()
    rec = Recorder(project, state)
    manifest, profile, calibration = _inputs(project)
    info = check(project)
    result = suggest_for_diff(info['diff'], manifest, profile, calibration, _latest_profile_diff(data, info['build_id']),
                              enclosing_functions(project, info['diff']))
    if applied:
        tasks = sorted({s['task'] for s in result['suggestions'] if any(r['id'] == applied for r in s['remedies'])})
        data.setdefault('applied_remedies', []).append({'remedy': applied, 'build': info['build_id'], 'tasks': tasks,
                                                        'resolved': False})
        cal_path = project.path(project.config.get('calibration'))
        if cal_path:
            cal_path.parent.mkdir(parents=True, exist_ok=True)
            cal_path.write_text(json.dumps(record_remedy(calibration, applied, applied=True), indent=2), encoding='utf-8')
        state.save(data)
        return {'status': 'recorded', 'code': 0, 'remedy': applied, 'tasks': tasks,
                'summary': f"Recorded remedy {applied} for {', '.join(tasks) or 'this change'}. The next HIL result "
                           'confirms or refutes it. Run `hil run`.'}
    dropped = 0
    if llm:
        if client is None:
            from ..advisor.judge import judge_from_env
            try:
                client = judge_from_env()
            except ValueError as exc:
                raise HilError(str(exc), 2) from exc
            if client is None:
                raise HilError('LLM patches need AGENT_TRACER_JUDGE (openai|anthropic) and related variables; '
                               'an on-prem OpenAI-compatible vLLM endpoint works.', 2)
        require = bool((project.config.get('verify') or {}).get('command'))
        hardware = ', '.join((manifest.get('target_hardware') or ['the target']))
        for s in result['suggestions'][:top]:
            target = project.root / s['path'] if s['path'] else None
            if not target or not target.exists():
                continue
            kept = []
            for p in propose(client, s, target.read_text(encoding='utf-8', errors='replace'), max_patches, hardware):
                checks = verify(project, p['diff'], s['score_before'], manifest, profile, calibration)
                if verified(checks, require):
                    kept.append({**p, 'score_after': checks['score_after'], 'verify': checks['verify']})
                else:
                    dropped += 1
            for p, path in zip(kept, write_patches(project, s['id'], kept)):
                p['file'] = path
            s['patches'] = [{k: v for k, v in p.items() if k != 'diff'} for p in kept]
            if not require and kept:
                s['patch_note'] = 'No verify command in .hil.json: patches were re-scored but not built or tested.'
    rec.emit('hil.suggestions', 'hil-loop', {'build': info['build_id'], 'score': result['score'],
                                              'suggestions': [{'id': s['id'], 'top_remedy': s['remedies'][0]['id'] if s['remedies'] else None,
                                                               'targeted': s['targeted']} for s in result['suggestions']],
                                              'combined': result['combined'], 'llm_patches_dropped': dropped})
    state.save(data)
    return {'status': 'suggested', 'code': 0, 'build': info['build_id'], **result, 'llm_patches_dropped': dropped,
            'summary': _suggest_summary(result, dropped, llm)}


def _suggest_summary(result: dict, dropped: int, llm: bool) -> str:
    if not result['suggestions']:
        return f"No HIL-impact suggestions: predicted impact {result['tier']} ({result['score']:.2f}) with no risky pattern."
    lines = [f"Predicted impact {result['tier']} ({result['score']:.2f})."]
    if result['combined']:
        c = result['combined']
        lines[0] += f" Applying the top remedy for every flag: → {c['score_after']:.2f} ({c['tier_after']})."
    for i, s in enumerate(result['suggestions'][:5], 1):
        r = s['remedies'][0]
        tag = f" [{s['target_reason']}]" if s['targeted'] else ''
        lines.append(f"{i}. {s['title']} in {s['path']} ({s['task']}){tag}: `{s['line']}`")
        lines.append(f"   Best: {r['title']} — {s['score_before']:.2f} → {r['score_after']:.2f}. Trade-off: {r['tradeoff']} "
                     f"Prove it: {r['verify']}")
        others = [f"{o['title']} (→ {o['score_after']:.2f})" for o in s['remedies'][1:]]
        if others:
            lines.append('   Also: ' + '; '.join(others))
        for p in s.get('patches') or []:
            lines.append(f"   Verified patch ({p['remedy']}, → {p['score_after']:.2f}): {p['file']} — {p['explanation']}")
        if s.get('patch_note'):
            lines.append(f"   Note: {s['patch_note']}")
    if llm:
        lines.append(f"{dropped} proposed patch(es) failed verification and were dropped.")
    lines.append('After applying a remedy: `hil suggest --applied <remedy-id>`, then `hil run`. '
                 'Never change budgets, scenarios or outputs.')
    return '\n'.join(lines)


def enclosing_functions(project: Project, diff: str) -> dict[str, set]:
    """Functions that contain the added lines, found by scanning the current file upward for a signature.

    Diff hunk headers usually name the function, but not for hunks near the top of a file; this fills the gap
    so suggestions can be matched to the functions a HIL profile diff names. Each added line is located by its
    line number in the hunk, so a line that also appears earlier in the file (a lock, a log call) is credited to
    the function it was added to. Without a usable number (``*** Update File:`` patches, or the file changed
    since the diff was taken) the first identical line in the file is used.
    """
    out: dict[str, set] = {}
    for path, added in _added_lines(diff).items():
        target = project.root / path
        if not added or not target.is_file():
            continue
        lines = target.read_text(encoding='utf-8', errors='replace').splitlines()
        for number, new in added:
            if not new.strip():
                continue
            if number is not None and 0 < number <= len(lines) and lines[number - 1] == new:
                at = number - 1
            else:
                at = next((i for i, line in enumerate(lines) if line == new), None)
            if at is None:
                continue
            for j in range(at, -1, -1):
                m = SIGNATURE.match(lines[j])
                if m and m.group(1) not in ('if', 'for', 'while', 'switch', 'return', 'sizeof'):
                    out.setdefault(path, set()).add(m.group(1))
                    break
    return out


HUNK_HEADER = re.compile(r'^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@')
PATCH_FILE = re.compile(r'^\*\*\* (?:Update|Add|Delete) File: (.+)$')


def _added_lines(diff: str) -> dict[str, list[tuple[int | None, str]]]:
    """Added lines per file as (1-based line number in the new file, or None when the diff has none, text)."""
    out: dict[str, list[tuple[int | None, str]]] = {}
    current, number, old_left, new_left = None, None, 0, 0
    for line in (diff or '').splitlines():
        if old_left > 0 or new_left > 0:  # inside a numbered hunk: every line is content
            if line.startswith('+'):
                if current is not None:
                    out[current].append((number, line[1:]))
                number += 1
                new_left -= 1
            elif line.startswith('-'):
                old_left -= 1
            elif not line.startswith('\\'):  # "\ No newline at end of file" counts for neither side
                number += 1
                old_left -= 1
                new_left -= 1
            continue
        header = PATCH_FILE.match(line)
        if header:
            current, number = header.group(1).strip(), None
            out.setdefault(current, [])
            continue
        if line.startswith('+++ '):
            target = line[4:].split('\t')[0].strip()
            target = target[2:] if target.startswith('b/') else target  # git's default destination prefix
            current = None if target == '/dev/null' else target
            if current:
                out.setdefault(current, [])
            continue
        hunk = HUNK_HEADER.match(line)
        if hunk:
            old_left = 1 if hunk.group(1) is None else int(hunk.group(1))
            number = int(hunk.group(2))
            new_left = 1 if hunk.group(3) is None else int(hunk.group(3))
            continue
        if line.startswith(('--- ', 'diff --git', '@@')):
            continue
        if current is not None and line.startswith('+'):  # unnumbered patch: position unknown
            out[current].append((None, line[1:]))
    return out
