"""Malformed .hil.json sections fail as HilError (exit 2), not a traceback.

``build``, ``runner``, ``budget`` and ``tracer`` are read with ``.get``; a
scalar there (``"budget": 4``, ``"runner": "http"``) used to crash ``hil run``
with AttributeError, which the CLI reported as exit 1, the code for "failed
on HIL".
"""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.__main__ import main as cli
from backend.hil.config import HilError, load_project

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}


def write(root, **overrides):
    cfg = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'base_ref': 'main',
           'poll_seconds': 0, 'timeout_minutes': 0.05, **overrides}
    (root / '.hil.json').write_text(json.dumps(cfg))


@pytest.mark.parametrize('section,value', [
    ('budget', 4), ('budget', 'none'), ('runner', 'http'), ('build', 'make'),
    ('tracer', 'http://localhost:8000'), ('runner', ['mock']),
])
def test_scalar_section_is_a_config_error(tmp_path, section, value):
    write(tmp_path, **{section: value})
    with pytest.raises(HilError) as exc:
        load_project(tmp_path)
    assert exc.value.code == 2 and f'"{section}" must be an object' in str(exc.value)


@pytest.mark.parametrize('jobs', ['4', True, -1, [4]])
def test_bad_jobs_per_session_is_a_config_error(tmp_path, jobs):
    write(tmp_path, budget={'jobs_per_session': jobs})
    with pytest.raises(HilError) as exc:
        load_project(tmp_path)
    assert exc.value.code == 2 and 'jobs_per_session' in str(exc.value)


@pytest.mark.parametrize('overrides', [
    {}, {'budget': None}, {'runner': None, 'tracer': None, 'build': None},
    {'budget': {'jobs_per_session': None}}, {'budget': {'jobs_per_session': 0}}, {'budget': {}},
    {'budget': {'jobs_per_session': 2.0}},
])
def test_valid_sections_still_load(tmp_path, overrides):
    write(tmp_path, **overrides)
    assert load_project(tmp_path).config['perf_manifest'] == 'perf/manifest.json'


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    write(tmp_path)
    for args in (['init', '-q', '-b', 'main'], ['config', 'user.email', 't@t'], ['config', 'user.name', 't'],
                 ['add', '-A'], ['commit', '-qm', 'init']):
        subprocess.run(['git', *args], cwd=tmp_path, check=True, capture_output=True)
    src = tmp_path / 'src/brake/torque.c'
    src.write_text(src.read_text().replace('    float out = requested;\n', '    float out = requested;\n    v.push_back(out);\n'))
    return tmp_path


def test_run_with_scalar_budget_exits_2_not_traceback(repo, capsys):
    write(repo, budget=4)
    with pytest.raises(HilError):
        core.run(load_project(repo))
    assert cli(['--cwd', str(repo), 'run']) == 2
