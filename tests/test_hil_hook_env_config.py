"""The HIL hooks honour AGENT_HIL_CONFIG when no .hil.json sits at or above the cwd."""
import json
import subprocess

import pytest

from backend.hil.hook import run as hook

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
CONFIG = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
          'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05,
          'runner': {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0,
                     'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}}}}
PUSH = {'tool_name': 'Bash', 'tool_input': {'command': 'git push origin feature'}}


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    """A git repo whose HIL config is named something other than .hil.json."""
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / 'hil-orin.json').write_text(json.dumps(CONFIG))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    p = tmp_path / 'src/brake/torque.c'
    p.write_text(BASE.replace('    float out = requested;\n', '    float out = requested;\n    v.push_back(out);\n'))
    return tmp_path


def test_pretool_blocks_push_with_env_config(repo, monkeypatch):
    monkeypatch.setenv('AGENT_HIL_CONFIG', str(repo / 'hil-orin.json'))
    code, message = hook('pretool', {'cwd': str(repo), **PUSH})
    assert code == 2
    assert 'push blocked' in message


def test_stop_reminds_with_env_config(repo, monkeypatch):
    monkeypatch.setenv('AGENT_HIL_CONFIG', str(repo / 'hil-orin.json'))
    code, message = hook('stop', {'cwd': str(repo)})
    assert code == 2
    assert 'needs HIL' in message


def test_missing_env_config_blocks_push(repo, monkeypatch):
    # An explicit config that cannot be read fails closed for pushes, like an invalid .hil.json does.
    monkeypatch.setenv('AGENT_HIL_CONFIG', str(repo / 'nope.json'))
    code, message = hook('pretool', {'cwd': str(repo), **PUSH})
    assert code == 2
    assert 'could not run' in message
    assert hook('stop', {'cwd': str(repo)})[0] == 0


def test_empty_env_config_still_means_unconfigured(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_HIL_CONFIG', '')
    assert hook('pretool', {'cwd': str(tmp_path), **PUSH}) == (0, '')
    assert hook('stop', {'cwd': str(tmp_path)}) == (0, '')


def test_no_config_anywhere_is_never_blocked(tmp_path, monkeypatch):
    monkeypatch.delenv('AGENT_HIL_CONFIG', raising=False)
    assert hook('pretool', {'cwd': str(tmp_path), **PUSH}) == (0, '')
    assert hook('stop', {'cwd': str(tmp_path)}) == (0, '')
