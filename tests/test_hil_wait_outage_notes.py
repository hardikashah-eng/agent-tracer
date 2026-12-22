"""A long farm outage during `hil wait` must not repeat the same note on every poll.

docs/HIL_AGENT_LOOP.md: "An unreachable farm is treated as transient until the timeout."
`wait()` keeps polling through a `HilError` with code 5 from `runner.status`; these tests pin
that it notes each outage once instead of once per poll, so the outcome's `notes` and `summary`
(both returned in full by the CLI and the MCP tool) stay a few lines however long the outage lasts.
"""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.config import HilError, load_project
from backend.hil.runners import MockRunner

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
UNREACHABLE = 'HIL farm unreachable: <urlopen error [Errno 111] Connection refused>'


def _git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    cfg = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
           'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 60,
           'runner': {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0,
                      'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}}}}
    (tmp_path / '.hil.json').write_text(json.dumps(cfg))
    _git(tmp_path, 'init', '-q', '-b', 'main')
    _git(tmp_path, 'config', 'user.email', 't@t')
    _git(tmp_path, 'config', 'user.name', 't')
    _git(tmp_path, 'add', '-A')
    _git(tmp_path, 'commit', '-qm', 'init')
    p = tmp_path / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('    float out = requested;\n', '    float out = requested;\n    std::lock_guard<std::mutex> g(m);\n'))
    return tmp_path


def _submitted(repo):
    out = core.run(load_project(repo), background=True)
    assert out['status'] == 'submitted'
    return out['job_id']


def _flaky_status(monkeypatch, errors):
    """MockRunner.status raises HilError for call n while errors(n) returns (message, code); else the real status."""
    real = MockRunner.status
    calls = {'n': 0}

    def status(self, job_id):
        calls['n'] += 1
        err = errors(calls['n'])
        if err:
            raise HilError(*err)
        return real(self, job_id)

    monkeypatch.setattr(MockRunner, 'status', status)
    return calls


def _outage_notes(out):
    return [n for n in out['notes'] if n.startswith('HIL farm')]


def test_long_outage_is_noted_once_then_the_job_finishes(repo, monkeypatch):
    job_id = _submitted(repo)
    calls = _flaky_status(monkeypatch, lambda n: (UNREACHABLE, 5) if n <= 200 else None)
    out = core.wait(load_project(repo), job_id, sleep=lambda _: None)
    assert calls['n'] == 201
    assert out['status'] == 'pass' and out['code'] == 0
    assert _outage_notes(out) == [UNREACHABLE]
    assert out['summary'].count(UNREACHABLE) == 1


def test_outage_past_the_timeout_reports_pending_with_one_note(repo, monkeypatch):
    job_id = _submitted(repo)
    _flaky_status(monkeypatch, lambda n: (UNREACHABLE, 5))
    clock = {'t': 1_000_000.0}

    def tick():
        clock['t'] += 1.0
        return clock['t']

    monkeypatch.setattr(core.time, 'time', tick)
    out = core.wait(load_project(repo), job_id, timeout_minutes=5, sleep=lambda _: None)  # ~150 polls
    assert out['status'] == 'pending' and out['code'] == 5
    assert _outage_notes(out) == [UNREACHABLE]


def test_changing_5xx_bodies_within_one_outage_are_one_note(repo, monkeypatch):
    # A gateway page often carries a request id or timestamp, so each poll's message differs.
    job_id = _submitted(repo)
    _flaky_status(monkeypatch, lambda n: (f'HIL farm returned 502: bad gateway (request {n})', 5) if n <= 50 else None)
    out = core.wait(load_project(repo), job_id, sleep=lambda _: None)
    assert out['status'] == 'pass'
    assert _outage_notes(out) == ['HIL farm returned 502: bad gateway (request 1)']


def test_a_second_distinct_outage_gets_its_own_note(repo, monkeypatch):
    cfg = json.loads((repo / '.hil.json').read_text())
    cfg['runner']['polls_until_done'] = 3
    (repo / '.hil.json').write_text(json.dumps(cfg))
    job_id = _submitted(repo)
    second = 'HIL farm returned 503: maintenance'

    def errors(n):
        if n <= 10:
            return (UNREACHABLE, 5)
        if 12 <= n <= 20:
            return (second, 5)
        if 22 <= n <= 30:
            return (UNREACHABLE, 5)  # same message as the first outage: not repeated
        return None

    _flaky_status(monkeypatch, errors)
    out = core.wait(load_project(repo), job_id, sleep=lambda _: None)
    assert out['status'] == 'pass'
    assert _outage_notes(out) == [UNREACHABLE, second]


def test_non_transient_status_errors_still_raise(repo, monkeypatch):
    job_id = _submitted(repo)
    _flaky_status(monkeypatch, lambda n: ('HIL farm refused the job: budget_exhausted', 3))
    with pytest.raises(HilError) as exc:
        core.wait(load_project(repo), job_id, sleep=lambda _: None)
    assert exc.value.code == 3
