"""A farm blip while re-submitting after a rig failure must not abort `hil wait`.

docs/HIL_AGENT_LOOP.md: "An unreachable farm is treated as transient until the timeout."
`wait()` already honours that for `runner.status`; these tests pin it for the
re-submit that follows an `infra_error`.
"""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.config import HilError, State, load_project
from backend.hil.runners import MockRunner

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}


def _git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


def _config(root, **runner):
    cfg = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
           'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05,
           'runner': {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 1,
                      'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}},
                      'effects': {'heap_alloc': 0.05}, **runner}}
    (root / '.hil.json').write_text(json.dumps(cfg))


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    _config(tmp_path)
    _git(tmp_path, 'init', '-q', '-b', 'main')
    _git(tmp_path, 'config', 'user.email', 't@t')
    _git(tmp_path, 'config', 'user.name', 't')
    _git(tmp_path, 'add', '-A')
    _git(tmp_path, 'commit', '-qm', 'init')
    p = tmp_path / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('    float out = requested;\n',
                                       '    float out = requested;\n    std::lock_guard<std::mutex> g(m);\n'))
    return tmp_path


def _flaky_submit(monkeypatch, fail_calls, code=5):
    """Make MockRunner.submit raise HilError(code) on the given 1-based call numbers."""
    real = MockRunner.submit
    calls = {'n': 0}

    def submit(self, request):
        calls['n'] += 1
        if calls['n'] in fail_calls:
            raise HilError('HIL farm unreachable: <urlopen error [Errno 111] Connection refused>', code)
        return real(self, request)

    monkeypatch.setattr(MockRunner, 'submit', submit)
    return calls


def test_transient_resubmit_error_is_noted_and_retried(repo, monkeypatch):
    # Call 1 is the first submit from `run`; call 2 is the re-submit after the rig failure.
    calls = _flaky_submit(monkeypatch, {2})
    out = core.run(load_project(repo))
    assert out['status'] == 'pass' and out['code'] == 0
    assert any('unreachable' in n for n in out['notes'])
    assert calls['n'] == 3
    # The failed re-submit placed no job, so it is not an attempt.
    assert out['attempts'] == 2


def test_transient_resubmit_error_until_timeout_reports_pending(repo, monkeypatch):
    sub = core.run(load_project(repo), background=True)
    _flaky_submit(monkeypatch, set(range(1, 1000)))
    out = core.poll(load_project(repo), sub['job_id'])
    assert out['status'] == 'pending' and out['code'] == 5
    assert any('unreachable' in n for n in out['notes'])
    # No new job was placed, so the attempt count and current job id are untouched.
    assert out['attempts'] == 1
    job = State(load_project(repo)).load()['jobs'][sub['job_id']]
    assert job['attempts'] == 1 and 'current' not in job


def test_non_transient_resubmit_error_still_raises(repo, monkeypatch):
    sub = core.run(load_project(repo), background=True)
    _flaky_submit(monkeypatch, set(range(1, 1000)), code=3)
    with pytest.raises(HilError) as exc:
        core.poll(load_project(repo), sub['job_id'])
    assert exc.value.code == 3
