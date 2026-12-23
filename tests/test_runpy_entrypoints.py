"""Regression tests: ``python -m backend.<pkg>.<module>`` runs without runpy's RuntimeWarning.

runpy warns ("found in sys.modules after import of package ... but prior to
execution") when a package's ``__init__`` imports the very submodule that
``python -m`` is about to run as ``__main__``. The module then exists twice,
once as ``backend.safety.requirements`` and once as ``__main__``, each with
its own classes and globals. ``python -m backend.safety.requirements`` did
this until the baseline code moved to ``backend.safety.baseline``.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MAIN_GUARD = re.compile(r"""^if __name__ == ['"]__main__['"]\s*:""", re.M)


def _runnable_modules() -> list[str]:
    """Dotted names of backend modules (not __main__.py) that have a __main__ guard."""
    names = []
    for path in sorted((ROOT / 'backend').rglob('*.py')):
        if path.name in ('__main__.py', '__init__.py') or 'node_modules' in path.parts:
            continue
        if MAIN_GUARD.search(path.read_text(encoding='utf-8')):
            names.append('.'.join(path.relative_to(ROOT).with_suffix('').parts))
    return names


def _env() -> dict:
    env = dict(os.environ)
    env['PYTHONPATH'] = str(ROOT) + os.pathsep + env.get('PYTHONPATH', '')
    env.pop('PYTHONWARNINGS', None)
    return env


RUNNABLE = _runnable_modules()


def test_runnable_modules_found():
    # Guards the scan itself: an empty list would make the next test pass vacuously.
    assert 'backend.safety.requirements' in RUNNABLE
    assert 'backend.safety.hook' in RUNNABLE


@pytest.mark.parametrize('module', RUNNABLE)
def test_package_init_does_not_import_runnable_module(module):
    """Importing the parent package must not load the module that ``-m`` would run."""
    package = module.rpartition('.')[0]
    code = f'import sys, {package}; print({module!r} in sys.modules)'
    result = subprocess.run([sys.executable, '-c', code], cwd=ROOT, env=_env(),
                            capture_output=True, text=True, timeout=60)
    if result.returncode != 0 and 'ModuleNotFoundError' in result.stderr:
        pytest.skip(f'{package} needs an optional dependency: {result.stderr.strip().splitlines()[-1]}')
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == 'False', (
        f'{package}/__init__.py imports {module}, so `python -m {module}` prints a runpy RuntimeWarning')


def test_requirements_cli_runs_without_runtime_warning(tmp_path):
    """The documented Jira conversion command runs clean, even with warnings turned into errors."""
    search = {'exported_at': '2026-11-27T10:00:00Z', 'issues': [
        {'key': 'SWR-142', 'fields': {'summary': 'Clamp brake torque', 'status': {'name': 'Approved'},
                                      'customfield_1': {'value': 'B'}, 'components': [{'name': 'brake_ctrl'}]}}]}
    src, dst = tmp_path / 'jira.json', tmp_path / 'reqs.json'
    src.write_text(json.dumps(search), encoding='utf-8')
    result = subprocess.run(
        [sys.executable, '-W', 'error::RuntimeWarning', '-m', 'backend.safety.requirements', str(src),
         '--asil-field', 'customfield_1', '-o', str(dst)],
        cwd=ROOT, env=_env(), capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert 'RuntimeWarning' not in result.stderr
    baseline = json.loads(dst.read_text(encoding='utf-8'))
    assert baseline['requirements'][0]['id'] == 'SWR-142'
    assert baseline['requirements'][0]['asil'] == 'B'


def test_requirements_module_keeps_its_public_names():
    """Old import paths still work and hand back the same objects as the package."""
    import backend.safety as safety
    from backend.safety import baseline, requirements

    for name in ('Baseline', 'from_jira', 'load_baseline', 'DEFAULT_APPROVED'):
        assert getattr(requirements, name) is getattr(baseline, name)
    for name in ('Baseline', 'from_jira', 'load_baseline'):
        assert getattr(safety, name) is getattr(baseline, name)
    assert callable(requirements.main)
