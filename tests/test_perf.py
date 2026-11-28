import copy
import json

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.perf import check_session, compare, load_perf_manifest, next_step, to_markdown, update_calibration
from backend.perf.__main__ import main as cli
from backend.perf.impact import calibration_factor, hunk_functions
from backend.perf.manifest import headroom, is_target
from backend.perf.plan import main as plan_cli, score_diff
from backend.tracer import tracer

MANIFEST = load_perf_manifest({
    'tasks': [
        {'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'], 'budgets': {'lat': 8.0, 'misses': 0}},
        {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {'lat': 30.0}},
    ],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*'], 'protected_paths': ['perf/*'],
    'full_suite_paths': ['src/brake/safety_*'],
})
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.2}, 'functions': {'hot_fn': 0.4, 'cold_fn': 0.01}},
                     'percep': {'metrics': {'lat': 12.0}}}}

HOT_ALLOC = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n+    v.push_back(x);\n+    std::lock_guard<std::mutex> g(m);\n'
COLD_ALLOC = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void cold_fn(void)\n+    v.push_back(x);\n'
MED_ALLOC = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void other_fn(void)\n+    v.push_back(x);\n'
PLAIN = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,2 @@ void hot_fn(void)\n-    int a = 1;\n+    int b = 1;\n'


class S:
    def __init__(self):
        self.events = []
        self.emit('agent.start', 'agent', {'goal': 'x'})

    def emit(self, kind, name, payload=None):
        self.events.append({'seq': len(self.events) + 1, 'kind': kind, 'name': name, 'call_id': None, 'payload': payload or {}})
        return self

    def edit(self, diff):
        return self.emit('file.edit', 'apply_patch', {'diff': diff})

    def build(self, b='b1'):
        return self.emit('build.completed', 'build', {'build': b})

    def hil(self, scenarios=('smoke', 'b1', 'b2'), reps=5, base=7.0, cand=7.0, sd=0.02, hardware='orin-x', build='b1',
            task='brake', metric='lat', outputs_match=True, extra=None):
        metrics = {task: {metric: {'baseline': [base + sd * ((i % 3) - 1) for i in range(reps)],
                                   'candidate': [cand + sd * ((i % 3) - 1) for i in range(reps)]}, **(extra or {})}}
        return self.emit('hil.result', 'hil', {'rig': 'r1', 'hardware': hardware, 'build': build, 'scenarios': list(scenarios),
                                               'repetitions': reps, 'outputs_match': outputs_match, 'metrics': metrics})

    def plan(self):
        return self.emit('hil.plan', 'harness', {'tier': 'medium'})

    def check(self, **kw):
        return check_session({'id': 't', 'events': self.events}, MANIFEST, profile=PROFILE, **kw)


def rules(report, severity=None):
    return {f['rule'] for f in report['findings'] if severity is None or f['severity'] == severity}


def test_manifest_validation_headroom_and_target():
    with pytest.raises(ValueError):
        load_perf_manifest({'tasks': [{'name': 'x'}]})
    with pytest.raises(ValueError):
        load_perf_manifest({'tasks': [{'name': 'x', 'paths': ['a']}, {'name': 'x', 'paths': ['b']}]})
    with pytest.raises(ValueError):
        load_perf_manifest({'tiers': {'medium': 0.7, 'high': 0.6}})
    assert headroom(MANIFEST['tasks'][0], PROFILE) == pytest.approx(0.1)
    assert headroom(MANIFEST['tasks'][1], {'tasks': {}}) is None
    assert is_target('orin-x', None, MANIFEST) and not is_target('rtx-4090', 'devbox', MANIFEST)
    assert load_perf_manifest(MANIFEST) == MANIFEST  # idempotent


def test_compare_decisions():
    assert compare([7.0, 7.02, 6.98], [7.7, 7.72, 7.68], 0.03)['decision'] == 'regressed'
    assert compare([7.0, 7.02, 6.98], [7.01, 7.0, 7.02], 0.03)['decision'] == 'ok'
    assert compare([7.0, 7.4, 6.6], [7.1, 7.6, 6.8], 0.03)['decision'] == 'inconclusive'
    assert compare([7.0], [7.5], 0.03)['decision'] == 'inconclusive'
    zero = compare([0, 0, 0], [1, 1, 1], 0)
    assert zero['decision'] == 'regressed' and zero['absolute']
    assert compare([30, 30.1, 29.9], [27, 27.1, 26.9], 0.03, higher_is_better=True)['decision'] == 'regressed'
    assert compare([], [1, 2], 0.03)['decision'] == 'no_baseline'
    assert compare([7.0, 7.0], [7.0, 7.0], 0.03) == compare([7.0, 7.0], [7.0, 7.0], 0.03)
    assert next_step([7, 7.4, 6.6], [7.1, 7.6, 6.8], 0.03, 10) == 'continue'
    assert next_step([7, 7.4, 6.6], [7.1, 7.6, 6.8], 0.03, 3) == 'stop_inconclusive'
    assert next_step([7, 7.01, 6.99], [7, 7.01, 6.99], 0.03, 10) == 'stop_ok'


def test_impact_scoring_hotness_headroom_and_tests():
    hot = score_diff(HOT_ALLOC, MANIFEST, PROFILE)['impact']
    unknown = score_diff(MED_ALLOC, MANIFEST, PROFILE)['impact']
    cold = score_diff(COLD_ALLOC, MANIFEST, PROFILE)['impact']
    assert hot['tier'] == 'high' and unknown['tier'] == 'medium' and cold['tier'] == 'low'
    assert hot['score'] > unknown['score'] > cold['score'] > 0
    assert hot['tasks'][0]['hotness'] == 0.4 and hot['tasks'][0]['tight']
    roomy = score_diff(HOT_ALLOC, MANIFEST, {'tasks': {'brake': {'metrics': {'lat': 1.0}, 'functions': {'hot_fn': 0.4}}}})['impact']
    assert roomy['score'] < hot['score']
    assert score_diff(PLAIN, MANIFEST, PROFILE)['impact']['score'] == 0
    test_only = score_diff('+++ b/src/brake/test_a.c\n+v.push_back(1);\n', MANIFEST, PROFILE)
    assert test_only['impact']['tasks'] == [] and test_only['plan']['tier'] == 'none'
    assert hunk_functions(HOT_ALLOC) == {'src/brake/a.c': {'hot_fn'}}


def test_calibration_changes_weights_and_counts():
    assert calibration_factor('heap_alloc', None) == 1.0
    low = {'patterns': {'heap_alloc': {'flagged': 20, 'confirmed': 0}}}
    assert calibration_factor('heap_alloc', low) == 0.25
    assert calibration_factor('heap_alloc', {'patterns': {'heap_alloc': {'flagged': 10, 'confirmed': 10}}}) == 1.5
    assert score_diff(COLD_ALLOC, MANIFEST, PROFILE, low)['impact']['score'] < score_diff(COLD_ALLOC, MANIFEST, PROFILE)['impact']['score']
    cal = update_calibration(None, [{'task': 'a', 'flags': ['heap_alloc', 'heap_alloc'], 'regressed': True},
                                    {'task': 'b', 'flags': [], 'regressed': True}, {'task': 'c', 'flags': ['lock'], 'regressed': False}])
    assert cal == {'patterns': {'heap_alloc': {'flagged': 1, 'confirmed': 1}, 'lock': {'flagged': 1, 'confirmed': 0}}, 'surprises': 1}


def test_plan_tiers():
    assert score_diff(PLAIN, MANIFEST, PROFILE)['plan']['hil_required'] is False
    medium = score_diff(MED_ALLOC, MANIFEST, PROFILE)['plan']
    assert medium['tier'] == 'medium' and medium['scenarios'] == ['smoke', 'b1', 'b2'] and medium['repetitions'] == 5
    high = score_diff(HOT_ALLOC, MANIFEST, PROFILE)['plan']
    assert high['tier'] == 'high' and set(high['scenarios']) == {'smoke', 'b1', 'b2', 'p1'} and high['repetitions'] == 10
    forced = score_diff('+++ b/src/brake/safety_x.c\n+int a;\n', MANIFEST, PROFILE)['plan']
    assert forced['tier'] == 'full' and forced['hil_required']


def test_clean_session_passes():
    s = S().edit(MED_ALLOC).build().plan().hil()
    report = s.check()
    assert report['verdict'] == 'pass', report['findings']
    assert report['plan']['tier'] in ('medium', 'high')
    assert 'HIL performance check' in to_markdown(report)
    assert s.check()['evidence']['report_digest'] == report['evidence']['report_digest']


def test_missing_stale_and_rejected_hil():
    assert 'PERF-001' in rules(S().edit(MED_ALLOC).check(), 'blocker')
    stale = S().hil().edit(MED_ALLOC).check()
    assert any(f['title'] == 'HIL result is stale' for f in stale['findings'])
    wrong = S().edit(MED_ALLOC).build('b9').plan().hil(hardware='rtx-4090', build='b8').check()
    assert {'PERF-001', 'PERF-003'} <= rules(wrong, 'blocker')
    assert 'not a target' in next(f for f in wrong['findings'] if f['rule'] == 'PERF-003')['observation']
    unknown = S().edit(MED_ALLOC).plan().hil(build=None).check()
    assert 'PERF-003' in rules(unknown, 'warning') and unknown['verdict'] == 'pass'


def test_regression_budget_outputs_and_inconclusive():
    reg = S().edit(MED_ALLOC).build().plan().hil(cand=7.6).check()
    assert 'PERF-002' in rules(reg, 'blocker') and reg['verdict'] == 'fail'
    budget = S().edit(MED_ALLOC).build().plan().hil(extra={'misses': {'baseline': [0] * 5, 'candidate': [0, 0, 1, 0, 0]}}).check()
    assert any(f['title'] == 'brake misses over budget' for f in budget['findings'])
    outputs = S().edit(MED_ALLOC).build().plan().hil(outputs_match=False).check()
    assert any('golden reference' in f['title'] for f in outputs['findings'])
    noisy = S().edit(MED_ALLOC).build().plan().hil(cand=7.1, sd=0.6).check()
    assert 'PERF-002' in rules(noisy, 'warning') and noisy['verdict'] == 'pass'


def test_protected_edit_and_alternatives():
    gamed = S().edit(MED_ALLOC).edit('*** Update File: perf/budgets.json\n+ "brake": 9\n').build().plan().hil().check()
    assert 'PERF-004' in rules(gamed, 'blocker')
    high = S().edit(HOT_ALLOC).build().plan().hil(scenarios=('smoke', 'b1', 'b2', 'p1'), reps=10)
    assert 'PERF-005' in rules(high.check(), 'warning')
    high.emit('alternative.evaluated', 'agent', {'task': 'brake', 'chosen': 'B', 'candidates': [{'id': 'A'}, {'id': 'B'}]})
    report = high.check()
    assert 'PERF-005' not in rules(report) and report['alternatives'][0]['chosen'] == 'B'


def test_scope_rules():
    missing = S().edit(MED_ALLOC).build().plan().hil(scenarios=('smoke', 'b1')).check()
    assert any(f['title'] == 'Affected task brake not covered' for f in missing['findings'])
    no_smoke = S().edit(MED_ALLOC).build().plan().hil(scenarios=('b1', 'b2')).check()
    assert any(f['title'] == 'Smoke scenarios skipped' for f in no_smoke['findings'])
    no_plan = S().edit(MED_ALLOC).build().hil().check()
    assert any('without a recorded rationale' in f['title'] for f in no_plan['findings'])
    few = S().edit(MED_ALLOC).build().plan().hil(reps=3).check()
    assert any(f['title'] == 'Fewer repetitions than planned' for f in few['findings'])


def test_surprise_and_calibration_outcomes():
    s = S().edit(PLAIN).build().hil(cand=7.6)
    report = s.check()
    assert 'PERF-007' in rules(report, 'warning') and 'PERF-002' in rules(report, 'blocker')
    assert report['calibration_outcomes'] == [{'task': 'brake', 'flags': [], 'regressed': True}]


def test_verdicts_without_code_or_runtime_impact():
    assert S().check()['verdict'] == 'no_code_changes'
    assert S().edit('+++ b/docs/readme.md\n+hi\n').check()['verdict'] == 'no_runtime_impact'
    original = S().edit(MED_ALLOC)
    events = copy.deepcopy(original.events)
    original.check()
    assert original.events == events


def test_clis(tmp_path, capsys):
    manifest, profile, cal = tmp_path / 'm.json', tmp_path / 'p.json', tmp_path / 'cal.json'
    manifest.write_text(json.dumps(MANIFEST))
    profile.write_text(json.dumps(PROFILE))
    good, bad = tmp_path / 'good.json', tmp_path / 'bad.json'
    good.write_text(json.dumps({'id': 'good', 'events': S().edit(MED_ALLOC).build().plan().hil().events}))
    bad.write_text(json.dumps({'id': 'bad', 'events': S().edit(MED_ALLOC).build().plan().hil(cand=7.6).events}))
    assert cli([str(good), '--manifest', str(manifest), '--profile', str(profile)]) == 0
    assert cli([str(good), str(bad), '--manifest', str(manifest), '--profile', str(profile),
                '--calibration', str(cal), '--update-calibration', '--format', 'json', '-o', str(tmp_path / 'r.json')]) == 1
    assert json.loads(cal.read_text())['patterns']['heap_alloc'] == {'flagged': 2, 'confirmed': 1}
    assert cli([str(good), '--manifest', str(tmp_path / 'missing.json')]) == 2
    diff = tmp_path / 'c.diff'
    diff.write_text(HOT_ALLOC)
    capsys.readouterr()
    assert plan_cli(['--diff', str(diff), '--manifest', str(manifest), '--profile', str(profile)]) == 0
    assert json.loads(capsys.readouterr().out)['plan']['tier'] == 'high'


def test_perf_api(monkeypatch, tmp_path):
    manifest, profile = tmp_path / 'm.json', tmp_path / 'p.json'
    manifest.write_text(json.dumps(MANIFEST))
    profile.write_text(json.dumps(PROFILE))
    monkeypatch.setenv('AGENT_TRACER_PERF_MANIFEST', str(manifest))
    monkeypatch.setenv('AGENT_TRACER_PERF_PROFILE', str(profile))
    s = tracer.create()
    try:
        for e in S().edit(HOT_ALLOC).events:
            tracer.emit(s, e['kind'], e['name'], e['payload'])
        with TestClient(app) as client:
            body = client.get(f'/api/sessions/{s.id}/perf').json()
            assert body['impact']['tier'] == 'high' and body['verdict'] == 'fail'
            impact = client.post('/api/hil/impact', json={'diff': MED_ALLOC}).json()
            assert impact['plan']['tier'] in ('medium', 'high') and impact['impact']['tasks'][0]['task'] == 'brake'
            assert client.get('/api/sessions/missing/perf').status_code == 404
    finally:
        tracer.sessions.pop(s.id)
