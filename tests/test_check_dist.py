"""tools/check_dist.py: the wheel and sdist carry the UI, its assets and every package file.

The unit tests build small archives in memory. The last test builds a real sdist
from a copy of this checkout and then runs setup.py's build_py inside it, the
step `pip install agent-tracer-<version>.tar.gz` takes; it is skipped where
setuptools is not installed.
"""
import importlib.util
import io
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import check_dist  # noqa: E402

INDEX = ('<!doctype html><html><head><link rel="icon" href="https://example.com/x.ico">'
         '<script type="module" crossorigin src="/assets/index-a1.js"></script>'
         '<link rel="stylesheet" crossorigin href="/assets/index-a1.css"></head><body><div id="root"></div></body></html>')
SIDECAR = '<!doctype html><html><head><script type="module" src="./assets/sidecar-b2.js?v=1"></script></head></html>'
UI = {
    'backend/ui/index.html': INDEX,
    'backend/ui/sidecar.html': SIDECAR,
    'backend/ui/assets/index-a1.js': 'console.log(1)',
    'backend/ui/assets/index-a1.css': 'body{}',
    'backend/ui/assets/sidecar-b2.js': 'console.log(2)',
}
PACKAGE = {
    'backend/__init__.py': '',
    'backend/cli.py': 'def main(): pass\n',
    'backend/evidence/__init__.py': '',
    'backend/evidence/schemas/evidence-pack-v0.json': '{}',
}
INFO = 'agent_tracer-2.0.0.dev0.dist-info'
METADATA = 'Metadata-Version: 2.1\nName: agent-tracer\nVersion: 2.0.0.dev0\n\n# README\nName: not a header\n'
ENTRY_POINTS = '[console_scripts]\nagent-tracer = backend.cli:main\n'


def wheel_files():
    return {**PACKAGE, **UI, f'{INFO}/METADATA': METADATA, f'{INFO}/entry_points.txt': ENTRY_POINTS,
            f'{INFO}/RECORD': ''}


def write_wheel(tmp_path, files, name='agent_tracer-2.0.0.dev0-py3-none-any.whl'):
    path = tmp_path / name
    with zipfile.ZipFile(path, 'w') as archive:
        for member, content in files.items():
            archive.writestr(member, content)
    return path


def write_sdist(tmp_path, files, top='agent_tracer-2.0.0.dev0'):
    path = tmp_path / f'{top}.tar.gz'
    with tarfile.open(path, 'w:gz') as archive:
        for member, content in files.items():
            data = content.encode()
            info = tarfile.TarInfo(f'{top}/{member}')
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def sdist_files(**changes):
    files = {**PACKAGE, **UI, 'pyproject.toml': '', 'setup.py': '', 'PKG-INFO': METADATA, 'README.md': '',
             'tools/bundle_ui.py': ''}
    for name, content in changes.items():
        if content is None:
            files.pop(name, None)
        else:
            files[name] = content
    return files


@pytest.fixture
def source(tmp_path):
    """A checkout with the package files above and the two pages Vite builds."""
    root = tmp_path / 'checkout'
    for name, content in PACKAGE.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(content)
    (root / 'backend' / '__pycache__').mkdir()
    (root / 'backend' / '__pycache__' / 'cli.cpython-313.pyc').write_bytes(b'')
    (root / 'frontend').mkdir()
    (root / 'frontend' / 'index.html').write_text('<script src="/src/main.jsx"></script>')
    (root / 'frontend' / 'sidecar.html').write_text('<script src="/src/sidecar.jsx"></script>')
    return root


def test_asset_refs_keep_local_files_only():
    assert check_dist.asset_refs(INDEX) == ['assets/index-a1.js', 'assets/index-a1.css']
    assert check_dist.asset_refs(SIDECAR) == ['assets/sidecar-b2.js']
    assert check_dist.asset_refs('<a href="#top"></a><img src="//cdn.example/x.png"><img src="data:image/png;base64,">') == []


def test_good_wheel_passes(tmp_path, source):
    problems, summary = check_dist.check_wheel(write_wheel(tmp_path, wheel_files()), source=source)
    assert problems == []
    assert summary == '12 files, UI with 3 assets'


def test_wheel_without_ui_fails_unless_api_only_is_allowed(tmp_path):
    files = {k: v for k, v in wheel_files().items() if not k.startswith('backend/ui/')}
    path = write_wheel(tmp_path, files)
    problems, _ = check_dist.check_wheel(path)
    assert problems == ['missing UI page backend/ui/index.html']
    assert check_dist.check_wheel(path, ui=False) == ([], '7 files, UI not required')


def test_missing_asset_and_missing_page_are_named(tmp_path, source):
    files = wheel_files()
    del files['backend/ui/assets/index-a1.css'], files['backend/ui/sidecar.html']
    path = write_wheel(tmp_path, files)
    problems, _ = check_dist.check_wheel(path, source=source)
    assert problems == ['backend/ui/index.html loads assets/index-a1.css, which is not in the archive',
                        'missing UI page backend/ui/sidecar.html']


def test_pages_come_from_the_checkout_and_default_to_index(tmp_path):
    files = wheel_files()
    del files['backend/ui/sidecar.html']
    assert check_dist.check_wheel(write_wheel(tmp_path, files))[0] == []


def test_empty_ui_build_is_flagged(tmp_path):
    files = wheel_files()
    files['backend/ui/index.html'] = '<html><body>nothing</body></html>'
    assert check_dist.check_wheel(write_wheel(tmp_path, files))[0] == [
        'backend/ui/index.html loads no JavaScript: the UI build looks empty']


def test_package_file_missing_from_wheel_is_named(tmp_path, source):
    files = wheel_files()
    del files['backend/evidence/schemas/evidence-pack-v0.json']
    problems, _ = check_dist.check_wheel(write_wheel(tmp_path, files), source=source)
    assert problems == ['backend/evidence/schemas/evidence-pack-v0.json is in the checkout but not in the wheel']


def test_metadata_entry_point_and_layout_are_checked(tmp_path):
    files = wheel_files()
    files[f'{INFO}/METADATA'] = METADATA.replace('Version: 2.0.0.dev0', 'Version: 1.9.0')
    files[f'{INFO}/entry_points.txt'] = '[console_scripts]\nagent-tracer = backend.main:main\n'
    files['tests/test_api.py'] = ''
    del files['backend/cli.py']
    problems, _ = check_dist.check_wheel(write_wheel(tmp_path, files))
    assert problems == [
        "METADATA Version '1.9.0' does not match the file name version '2.0.0.dev0'",
        f'entry point "agent-tracer = backend.cli:main" missing from {INFO}/entry_points.txt',
        f'top-level entries should be backend/ and {INFO}/ only, found backend, tests',
        'missing backend/cli.py',
    ]


def test_entry_point_in_another_section_does_not_count(tmp_path):
    files = wheel_files()
    files[f'{INFO}/entry_points.txt'] = '[gui_scripts]\nagent-tracer = backend.cli:main\n'
    assert check_dist.check_wheel(write_wheel(tmp_path, files))[0] == [
        f'entry point "agent-tracer = backend.cli:main" missing from {INFO}/entry_points.txt']


def test_files_that_must_never_ship(tmp_path):
    files = wheel_files()
    files['backend/__pycache__/cli.cpython-313.pyc'] = ''
    files['backend/ui/node_modules/react/index.js'] = ''
    files['backend/agent-tracer.sqlite3'] = ''
    files['backend/.env'] = ''
    problems, _ = check_dist.check_wheel(write_wheel(tmp_path, files))
    assert problems == [
        'backend/.env is an .env file and must not ship',
        'backend/__pycache__/cli.cpython-313.pyc is Python bytecode and must not ship',
        'backend/agent-tracer.sqlite3 is a trace store and must not ship',
        'backend/ui/node_modules/react/index.js is node_modules and must not ship',
    ]


def test_unreadable_and_misnamed_files(tmp_path):
    bad = tmp_path / 'agent_tracer-2.0.0.dev0-py3-none-any.whl'
    bad.write_bytes(b'not a zip')
    assert check_dist.check(bad)[0][0].startswith('cannot read wheel:')
    assert check_dist.check(tmp_path / 'pack.zip') == (['pack.zip: not a .whl or .tar.gz file'], '')
    problems, _ = check_dist.check_wheel(write_wheel(tmp_path, wheel_files(), name='other_name-1.0-py3-none-any.whl'))
    assert "wheel file name starts with 'other_name', expected 'agent_tracer'" in problems


def test_good_sdist_passes(tmp_path, source):
    problems, summary = check_dist.check_sdist(write_sdist(tmp_path, sdist_files()), source=source)
    assert problems == []
    assert summary == '14 files, prebuilt UI with 3 assets'


def test_sdist_without_the_bundler_cannot_build(tmp_path):
    problems, _ = check_dist.check_sdist(write_sdist(tmp_path, sdist_files(**{'tools/bundle_ui.py': None})))
    assert problems == ['missing tools/bundle_ui.py: setup.py cannot build a wheel without it']


def test_sdist_without_prebuilt_ui_or_with_frontend_sources(tmp_path):
    files = {k: v for k, v in sdist_files().items() if not k.startswith('backend/ui/')}
    files['frontend/package.json'] = '{}'
    problems, _ = check_dist.check_sdist(write_sdist(tmp_path, files))
    assert problems == [
        'frontend/package.json is in the sdist: installing it would run npm instead of keeping the prebuilt UI',
        'missing UI page backend/ui/index.html (an install without Node would have no UI)',
    ]
    del files['frontend/package.json']
    assert check_dist.check_sdist(write_sdist(tmp_path, files), ui=False)[0] == []


def test_main_prints_each_file_and_exits_1_on_any_problem(tmp_path, source):
    good = write_wheel(tmp_path, wheel_files())
    sdist = write_sdist(tmp_path, sdist_files(**{'README.md': None}))
    out = io.StringIO()
    assert check_dist.main([str(good), str(sdist), '--source', str(source)], out=out) == 1
    assert out.getvalue().splitlines() == [
        f'ok   {good} (12 files, UI with 3 assets)',
        f'FAIL {sdist}',
        '  - missing README.md',
    ]
    out = io.StringIO()
    assert check_dist.main([str(good)], out=out) == 0


def _copy_checkout(dest):
    """Copy what setup.py reads, the way a clean CI checkout has it, plus a stand-in UI build."""
    for name in ('pyproject.toml', 'setup.py', 'README.md', 'MANIFEST.in', 'tools/bundle_ui.py'):
        if not (ROOT / name).exists():
            continue  # the sdist check then names what is missing
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(ROOT / name, dest / name)
    shutil.copytree(ROOT / 'backend', dest / 'backend',
                    ignore=shutil.ignore_patterns('__pycache__', '*.py[cod]', 'ui'))
    (dest / 'frontend').mkdir()
    for page in ('index.html', 'sidecar.html'):
        shutil.copy2(ROOT / 'frontend' / page, dest / 'frontend' / page)
    for name, content in UI.items():
        (dest / name).parent.mkdir(parents=True, exist_ok=True)
        (dest / name).write_text(content)


@pytest.mark.skipif(importlib.util.find_spec('setuptools') is None, reason='setuptools is not installed')
def test_real_sdist_carries_the_ui_and_builds_without_node(tmp_path):
    checkout = tmp_path / 'checkout'
    checkout.mkdir()
    _copy_checkout(checkout)
    dist = tmp_path / 'dist'
    env = {'PATH': '/nonexistent', 'HOME': str(tmp_path), 'PYTHONDONTWRITEBYTECODE': '1'}
    subprocess.run([sys.executable, 'setup.py', '-q', 'sdist', '-d', str(dist)], cwd=checkout, env=env,
                   check=True, capture_output=True)
    (sdist,) = dist.glob('*.tar.gz')
    problems, summary = check_dist.check_sdist(sdist, source=checkout)
    assert problems == []
    assert summary.endswith('prebuilt UI with 3 assets')

    unpacked = tmp_path / 'unpacked'
    with tarfile.open(sdist) as archive:
        if hasattr(tarfile, 'data_filter'):
            archive.extractall(unpacked, filter='data')
        else:  # Python before 3.10.12 has no extraction filters; this archive was just built here
            archive.extractall(unpacked)
    (top,) = unpacked.iterdir()
    # No npm on PATH and no frontend sources: setup.py must keep the prebuilt UI, as `pip install` of the sdist would.
    build = subprocess.run([sys.executable, 'setup.py', 'build_py', '-d', str(tmp_path / 'build')], cwd=top, env=env,
                           capture_output=True, text=True)
    assert build.returncode == 0, build.stderr
    built = tmp_path / 'build' / 'backend'
    assert (built / 'ui' / 'index.html').read_text() == INDEX
    assert (built / 'ui' / 'assets' / 'sidecar-b2.js').is_file()
    assert (built / 'evidence' / 'schemas' / 'evidence-pack-v0.json').is_file()
