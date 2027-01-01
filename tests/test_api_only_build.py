"""API-only builds: AGENT_TRACER_SKIP_UI_BUILD=1 leaves the UI out, and no build ships a stale one.

The subprocess tests run the real setup.py on a small copy of the project in tmp_path, so the
checkout's own build/ and backend/ui are never touched. They need setuptools and no network:
PATH points at an empty directory, so npm is never found.
"""
import os
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import bundle_ui  # noqa: E402

UI_FILES = ('backend/ui/index.html', 'backend/ui/assets/app.js')


def test_without_ui_drops_only_the_bundled_ui():
    files = [*UI_FILES, 'backend/evidence/schemas/evidence-pack-v0.json', 'backend/uikit.json']
    assert bundle_ui.without_ui(files, 'backend/ui') == ['backend/evidence/schemas/evidence-pack-v0.json', 'backend/uikit.json']
    absolute = [str(ROOT / f) for f in files]
    assert bundle_ui.without_ui(absolute, ROOT / 'backend' / 'ui') == absolute[2:]


def test_skip_requested_only_for_exactly_1():
    assert bundle_ui.skip_requested({'AGENT_TRACER_SKIP_UI_BUILD': '1'}) is True
    assert bundle_ui.skip_requested({'AGENT_TRACER_SKIP_UI_BUILD': '0'}) is False
    assert bundle_ui.skip_requested({}) is False


def make_project(tmp_path, *, ui=True, frontend=False):
    """A copy of the packaging files with a stand-in backend package; returns its root."""
    root = tmp_path / 'proj'
    (root / 'tools').mkdir(parents=True)
    for name in ('setup.py', 'pyproject.toml', 'tools/bundle_ui.py'):
        shutil.copy(ROOT / name, root / name)
    (root / 'README.md').write_text('stand-in\n')
    schemas = root / 'backend' / 'evidence' / 'schemas'
    schemas.mkdir(parents=True)
    (root / 'backend' / '__init__.py').write_text('')
    (root / 'backend' / 'evidence' / '__init__.py').write_text('')
    (schemas / 'evidence-pack-v0.json').write_text('{}')
    if ui:
        add_ui(root)
    if frontend:
        (root / 'frontend' / 'src').mkdir(parents=True)
        (root / 'frontend' / 'package.json').write_text('{}')
        (root / 'frontend' / 'src' / 'main.jsx').write_text('x')
    return root


def add_ui(root):
    for name in UI_FILES:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text('stale UI')


def run_setup(root, *args, skip=False):
    pytest.importorskip('setuptools')
    empty = root.parent / 'no-npm'
    empty.mkdir(exist_ok=True)
    env = {k: v for k, v in os.environ.items() if k != 'AGENT_TRACER_SKIP_UI_BUILD'}
    env['PATH'] = str(empty)
    if skip:
        env['AGENT_TRACER_SKIP_UI_BUILD'] = '1'
    result = subprocess.run([sys.executable, 'setup.py', '-q', *args], cwd=root, env=env,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout + result.stderr


def built_ui(root):
    ui = root / 'build' / 'lib' / 'backend' / 'ui'
    return sorted(p.relative_to(ui).as_posix() for p in ui.rglob('*') if p.is_file()) if ui.exists() else []


def test_skip_ui_build_leaves_out_a_ui_left_on_disk(tmp_path):
    root = make_project(tmp_path)
    run_setup(root, 'build_py', skip=True)
    assert built_ui(root) == []
    assert (root / 'build' / 'lib' / 'backend' / 'evidence' / 'schemas' / 'evidence-pack-v0.json').is_file()
    run_setup(root, 'sdist', '-d', 'dist', skip=True)
    (sdist,) = (root / 'dist').glob('*.tar.gz')
    with tarfile.open(sdist) as tar:
        names = tar.getnames()
    assert not [n for n in names if '/backend/ui/' in n]
    assert [n for n in names if n.endswith('backend/evidence/schemas/evidence-pack-v0.json')]


def test_build_without_skip_still_ships_the_ui_on_disk(tmp_path):
    root = make_project(tmp_path)
    run_setup(root, 'build_py')
    assert built_ui(root) == ['assets/app.js', 'index.html']


def test_build_drops_a_ui_left_in_the_build_directory(tmp_path):
    root = make_project(tmp_path)
    run_setup(root, 'build_py')
    assert built_ui(root)
    shutil.rmtree(root / 'backend' / 'ui')
    out = run_setup(root, 'build_py')
    assert 'API-only' in out
    assert built_ui(root) == []


def test_skip_build_after_a_full_build_drops_the_built_ui(tmp_path):
    root = make_project(tmp_path)
    run_setup(root, 'build_py')
    run_setup(root, 'build_py', skip=True)
    assert built_ui(root) == []


def test_api_only_note_is_shown(tmp_path):
    root = make_project(tmp_path, ui=False, frontend=True)
    out = run_setup(root, 'build_py')
    assert 'npm not found; building API-only package' in out
    assert built_ui(root) == []
