"""A HIL pass only clears the build for the scenarios it ran.

The calibration ledger lives in .hil/, outside the build id, and is rewritten after every
job. So the same tree can get a bigger plan later (a pattern confirmed as a regression on
another build raises its weight). A pass on the older, narrower plan must not clear the
gate or be reused by `hil run` for scenarios it never ran.
"""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.config import load_project
from backend.hil.hook import run as hook

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}},
                      {'name': 'steer_20ms', 'paths': ['src/steer'], 'scenarios': ['s1', 's2'],
                       'budgets': {'latency_p99_ms': 15.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*'],
            'tiers': {'medium': 0.3, 'high': 0.55}}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
TARGETED = {'smoke', 'b1', 'b2'}
FULL = {'smoke', 'b1', 'b2', 's1', 's2'}


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    runner = {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0,
              'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}}, 'effects': {}}
    (tmp_path / '.hil.json').write_text(json.dumps({
        'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
        'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05, 'runner': runner}))
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    p = tmp_path / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('    float out = requested;\n',
                                       '    float out = requested;\n    cudaDeviceSynchronize();\n'))
    return tmp_path


def calibrate(root, confirmed: bool):
    """Ledger as if other builds had confirmed (or refuted) the flagged pattern many times."""
    (root / '.hil').mkdir(exist_ok=True)
    entry = {'flagged': 20, 'confirmed': 20 if confirmed else 0}
    (root / '.hil/calibration.json').write_text(json.dumps({'patterns': {'host_device_sync': entry}, 'surprises': 0}))


def test_narrow_pass_does_not_clear_a_grown_plan(repo):
    project = load_project(repo)
    first = core.run(project)
    assert first['status'] == 'pass' and set(first['plan']['scenarios']) == TARGETED
    build = first['build']

    calibrate(repo, confirmed=True)
    info = core.check(project)
    assert info['build_id'] == build  # same content, same build id
    assert info['plan']['tier'] == 'high' and set(info['plan']['scenarios']) == FULL

    gate = core.gate(project)
    assert not gate['satisfied']
    assert 's1' in gate['reason'] and 's2' in gate['reason'] and 'hil run' in gate['reason']
    push = {'cwd': str(repo), 'tool_name': 'Bash', 'tool_input': {'command': 'git push origin feature'}}
    assert hook('pretool', push)[0] == 2


def test_run_measures_the_missing_scenarios_instead_of_reusing_the_narrow_pass(repo):
    project = load_project(repo)
    first = core.run(project)
    calibrate(repo, confirmed=True)

    second = core.run(project)
    assert not second['reused'] and second['job_id'] != first['job_id']
    assert set(second['plan']['scenarios']) == FULL and second['status'] == 'pass'
    assert core.gate(project)['satisfied']
    assert core.run(project)['reused']  # and that full pass is reused from now on


def test_a_wider_pass_still_clears_a_shrunk_plan(repo):
    project = load_project(repo)
    calibrate(repo, confirmed=True)
    first = core.run(project)
    assert set(first['plan']['scenarios']) == FULL and first['status'] == 'pass'

    calibrate(repo, confirmed=False)  # recalibrated plan now asks for less
    assert set(core.check(project)['plan']['scenarios']) <= TARGETED
    assert core.gate(project)['satisfied']
    again = core.run(project)
    assert again['reused'] and again['job_id'] == first['job_id']
