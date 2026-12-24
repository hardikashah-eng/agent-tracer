"""Copy the built React UI into backend/ui so it ships inside the Python package.

Usage: python tools/bundle_ui.py [--skip-build]
Runs `npm ci` and `npm run build` in frontend/ unless --skip-build is given or
frontend/dist is already newer than every source file, then copies frontend/dist
to backend/ui. Returns a short message instead of failing when Node is missing,
so an API-only install still works.

setup.py also uses skip_requested() and without_ui(): with AGENT_TRACER_SKIP_UI_BUILD=1 the
package leaves out backend/ui even when an earlier bundle left one on disk.
"""
import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path

SKIP_ENV = 'AGENT_TRACER_SKIP_UI_BUILD'
SOURCES = ('src', 'index.html', 'sidecar.html', 'package.json', 'package-lock.json', 'vite.config.js')


def _newest(paths):
    newest = 0.0
    for path in paths:
        if path.is_dir():
            newest = max([newest, *(p.stat().st_mtime for p in path.rglob('*') if p.is_file())])
        elif path.exists():
            newest = max(newest, path.stat().st_mtime)
    return newest


def dist_is_fresh(frontend):
    dist = frontend / 'dist'
    if not (dist / 'index.html').is_file():
        return False
    return _newest([dist]) >= _newest([frontend / name for name in SOURCES])


def skip_requested(env=None):
    """True when the build was asked for an API-only package (AGENT_TRACER_SKIP_UI_BUILD=1)."""
    env = os.environ if env is None else env
    return env.get(SKIP_ENV) == '1'


def without_ui(files, ui_dir):
    """Drop the files inside ui_dir (the bundled UI, backend/ui) from a list of data files."""
    ui = os.path.abspath(ui_dir)
    return [f for f in files if os.path.commonpath([ui, os.path.abspath(f)]) != ui]


def bundle_ui(root, *, build=True, run=subprocess.run, which=shutil.which):
    """Bundle frontend/dist into backend/ui; return a note when the UI was not bundled."""
    root = Path(root)
    frontend, target = root / 'frontend', root / 'backend' / 'ui'
    if not (frontend / 'package.json').is_file():
        return None if (target / 'index.html').is_file() else 'agent-tracer: no frontend sources; building API-only package'
    if build and not dist_is_fresh(frontend):
        npm = which('npm')
        if npm is None:
            if (target / 'index.html').is_file():
                return 'agent-tracer: npm not found; keeping the previously bundled UI'
            return 'agent-tracer: npm not found; building API-only package (install Node 20+ for the UI)'
        for args in (['ci', '--no-audit', '--no-fund'], ['run', 'build']):
            result = run([npm, *args], cwd=frontend, check=False)
            if result.returncode != 0:
                raise RuntimeError(f'npm {args[0]} failed with exit code {result.returncode}')
    dist = frontend / 'dist'
    if not (dist / 'index.html').is_file():
        return 'agent-tracer: frontend/dist missing; building API-only package'
    if target.exists():
        shutil.rmtree(target)
    shutil.copytree(dist, target)
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--skip-build', action='store_true', help='copy an existing frontend/dist without running npm')
    args = parser.parse_args(argv)
    message = bundle_ui(Path(__file__).resolve().parent.parent, build=not args.skip_build)
    print(message or 'agent-tracer: UI bundled into backend/ui', file=sys.stderr)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
