"""`--json` and `--cwd` work after the command too (`hil run --json`), not only before it."""
import json
import subprocess

import pytest

from backend.hil.__main__ import main as cli

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
CONFIG = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
          'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05,
          'runner': {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0,
                     'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}},
                     'effects': {'heap_alloc': 0.05}}}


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
    (tmp_path / '.hil.json').write_text(json.dumps(CONFIG))
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    torque = tmp_path / 'src/brake/torque.c'
    torque.write_text(BASE.replace('    float out = requested;\n', '    float out = requested;\n    float *b = malloc(64);\n'))
    return tmp_path


@pytest.mark.parametrize('command', ['check', 'status', 'gate', 'suggest'])
def test_json_after_the_command_prints_json(repo, capsys, command):
    code = cli([command, '--json', '--cwd', str(repo)])
    out = json.loads(capsys.readouterr().out)
    assert out['code'] == code
    assert out['status'] != 'error'


def test_run_json_after_the_command_submits_and_reports_json(repo, capsys):
    assert cli(['--cwd', str(repo), 'run', '--json']) == 1  # the malloc regresses on the mock rig
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'fail' and out['job_id']
    assert cli(['wait', out['job_id'], '--json', '--cwd', str(repo)]) == 1
    assert json.loads(capsys.readouterr().out)['job_id'] == out['job_id']


def test_global_options_before_the_command_still_work(repo, capsys):
    assert cli(['--json', '--cwd', str(repo), 'check']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'checked'
    assert cli(['--cwd', str(repo), 'check']) == 0
    assert capsys.readouterr().out.startswith('Build ')


def test_cwd_after_the_command_wins(repo, tmp_path_factory, capsys):
    elsewhere = tmp_path_factory.mktemp('no-config')
    assert cli(['--cwd', str(elsewhere), 'check', '--cwd', str(repo)]) == 0
    assert cli(['--cwd', str(repo), 'check', '--cwd', str(elsewhere)]) == 2
