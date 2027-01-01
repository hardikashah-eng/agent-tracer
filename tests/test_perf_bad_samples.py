"""HIL samples that are not numbers become a PERF-003 finding naming the task and metric, not a traceback.

A rig can report ``null`` for a run that timed out, a word such as ``"timeout"`` or ``NaN``.
Kept free of FastAPI so it runs where the web extras are not installed.
"""
import json
import math
import subprocess

import pytest

from backend.hil import core
from backend.hil.config import load_project
from backend.hil.runners import MockRunner
from backend.perf import check_session, load_perf_manifest
from backend.perf.__main__ import main as perf_cli

MANIFEST = load_perf_manifest({
    'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'], 'budgets': {'lat': 8.0}}],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*'],
})
DIFF = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n+    v.push_back(x);\n'


def session(metrics):
    events = [{'kind': 'agent.start', 'name': 'a', 'payload': {}},
              {'kind': 'file.edit', 'name': 'apply_patch', 'payload': {'diff': DIFF}},
              {'kind': 'build.completed', 'name': 'build', 'payload': {'build': 'b1'}},
              {'kind': 'hil.plan', 'name': 'harness', 'payload': {}},
              {'kind': 'hil.result', 'name': 'hil', 'payload': {
                  'rig': 'r1', 'hardware': 'orin-x', 'build': 'b1', 'scenarios': ['smoke', 'b1', 'b2'],
                  'repetitions': 3, 'outputs_match': True, 'metrics': metrics}}]
    for i, e in enumerate(events, 1):
        e['seq'] = i
    return {'id': 's1', 'events': events}


def lat(baseline, candidate):
    return {'brake': {'lat': {'baseline': baseline, 'candidate': candidate}}}


def bad_findings(report):
    return [f for f in report['findings'] if f['rule'] == 'PERF-003' and 'not numbers' in f['title']]


@pytest.mark.parametrize('bad', [None, 'timeout', [7.0], {'ms': 7.0}, True])
def test_bad_candidate_sample_is_a_named_blocker(bad):
    report = check_session(session(lat([7.0, 7.01, 6.99], [7.0, bad, 7.02])), MANIFEST)
    found = bad_findings(report)
    assert len(found) == 1
    f = found[0]
    assert f['severity'] == 'blocker' and f['task'] == 'brake' and f['title'].startswith('brake lat ')
    assert 'candidate' in f['observation'] and repr(bad)[:20] in f['observation']
    assert f['evidence_seqs'] == [5]
    assert report['verdict'] == 'fail'
    # the numeric runs are still compared
    row = next(a for a in report['hil']['analysis'] if a['task'] == 'brake' and a['metric'] == 'lat')
    assert row['n_candidate'] == 2 and row['n_baseline'] == 3


def test_bad_baseline_sample_is_named_too():
    report = check_session(session(lat([7.0, None, 'n/a'], [7.0, 7.01, 7.02])), MANIFEST)
    (f,) = bad_findings(report)
    assert '2 value(s)' in f['observation'] and '(baseline)' in f['observation']
    assert 'None' in f['observation'] and "'n/a'" in f['observation']


def test_nan_cannot_hide_a_budget_breach():
    # NaN made the candidate mean NaN, and NaN > budget is False, so a breach passed silently.
    report = check_session(session(lat([7.0, 7.01, 6.99], [9.0, math.nan, 9.1])), MANIFEST)
    titles = {f['title'] for f in report['findings']}
    assert 'brake lat over budget' in titles
    assert bad_findings(report) and report['verdict'] == 'fail'


def test_numeric_strings_are_measured_and_checked_against_the_budget():
    report = check_session(session(lat(['7.0', '7.01', '6.99'], ['9.0', '9.05', '9.1'])), MANIFEST)
    assert not bad_findings(report)
    row = next(a for a in report['hil']['analysis'] if a['metric'] == 'lat')
    assert row['budget_broken'] and row['budget_value'] == pytest.approx(9.05)
    assert row['decision'] == 'regressed'


@pytest.mark.parametrize('metrics', [
    {'brake': {'lat': [7.0, 7.1]}},          # samples without baseline/candidate
    {'brake': [7.0, 7.1]},                   # task entry is not a mapping
    ['brake', 7.0],                          # metrics is not a mapping
    {'brake': {'lat': {'baseline': [7.0, 7.0], 'candidate': 7.4}}},  # one value instead of a list
])
def test_malformed_metrics_are_named_not_raised(metrics):
    report = check_session(session(metrics), MANIFEST)
    assert bad_findings(report) and report['verdict'] == 'fail'


def test_empty_and_missing_samples_are_not_bad_samples():
    metrics = {'brake': {'lat': {'baseline': [7.0, 7.01, 6.99], 'candidate': [7.0, 7.01, 7.0]}, 'misses': None,
                         'jitter': {}, 'cpu': {'baseline': [], 'candidate': None}}}
    assert not bad_findings(check_session(session(metrics), MANIFEST))


def test_perf_cli_reports_the_bad_sample_and_fails_the_gate(tmp_path, capsys):
    path = tmp_path / 's.json'
    path.write_text(json.dumps(session(lat([7.0, 7.01, 6.99], [7.0, None, 7.02]))))
    manifest = tmp_path / 'perf.json'
    manifest.write_text(json.dumps({'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                                               'budgets': {'lat': 8.0}}],
                                    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*']}))
    assert perf_cli([str(path), '--manifest', str(manifest)]) == 1
    assert 'brake lat has samples that are not numbers' in capsys.readouterr().out


# The HIL loop: a rig result with a null sample used to raise inside `hil run`/`hil wait`,
# leaving the job pending, so every later `hil run` re-polled it and raised again.
HIL_MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                           'budgets': {'latency_p99_ms': 8.0}}],
                'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
HIL_PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
SOURCE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(SOURCE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(HIL_MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(HIL_PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    runner = {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0,
              'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}}}
    (tmp_path / '.hil.json').write_text(json.dumps({
        'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
        'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05, 'runner': runner}))
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    return tmp_path


def test_hil_run_with_a_null_rig_sample_fails_with_a_finding(repo, monkeypatch):
    real = MockRunner._result

    def with_timeout(self, request):
        result = real(self, request)
        result['metrics']['brake_10ms']['latency_p99_ms']['candidate'][1] = None
        return result

    monkeypatch.setattr(MockRunner, '_result', with_timeout)
    p = repo / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('    float out = requested;\n', '    float out = requested;\n    v.push_back(out);\n'))
    out = core.run(load_project(repo))
    assert out['status'] == 'fail' and out['code'] == 1
    assert any(f['rule'] == 'PERF-003' and f['title'] == 'brake_10ms latency_p99_ms has samples that are not numbers'
               for f in out['findings'])
    jobs = core.status(load_project(repo))['jobs']  # the job finished; it is not stuck pending
    assert [(j['status'], j['verdict']) for j in jobs] == [('done', 'fail')]
