"""Check a built wheel and sdist before they ship: the UI, its assets and every package file are inside.

Usage:
    python tools/check_dist.py dist/*.whl dist/*.tar.gz [--source .] [--no-ui]

A wheel passes when it holds backend/ui/index.html (and every page the frontend
builds), each /assets/ file those pages load, the `agent-tracer` entry point,
metadata whose version matches the file name, and, with --source, every file
under the checkout's backend/ package. An sdist passes when it holds what
setup.py needs to build that wheel without Node: tools/bundle_ui.py and the
prebuilt backend/ui, and no frontend/package.json (which would make setup.py
run npm). Both fail on files that must never ship (node_modules,
bytecode, SQLite stores, .env).

--no-ui accepts an API-only build (AGENT_TRACER_SKIP_UI_BUILD=1). Exit code 1
lists every problem; nothing is extracted to disk.
"""
import argparse
import configparser
import re
import sys
import tarfile
import zipfile
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath

PROJECT = 'agent-tracer'
SCRIPT_NAME, SCRIPT_TARGET = 'agent-tracer', 'backend.cli:main'
UI_PREFIX = 'backend/ui/'
# setup.py imports the UI bundler from tools/, so an sdist without it cannot build a wheel.
SDIST_REQUIRED = ('pyproject.toml', 'setup.py', 'PKG-INFO', 'README.md', 'tools/bundle_ui.py')
FORBIDDEN = (
    (re.compile(r'(^|/)node_modules/'), 'node_modules'),
    (re.compile(r'(^|/)__pycache__/|\.py[cod]$'), 'Python bytecode'),
    (re.compile(r'\.(sqlite3|sqlite3-wal|sqlite3-shm|sqlite|db)$'), 'a trace store'),
    (re.compile(r'(^|/)\.env$'), 'an .env file'),
)
SKIP_SOURCE = re.compile(r'(^|/)__pycache__/|\.py[cod]$|^backend/ui/')


class _AssetRefs(HTMLParser):
    """Collect the src and href values of a built HTML page."""

    def __init__(self):
        super().__init__()
        self.refs = []

    def handle_starttag(self, tag, attrs):
        for name, value in attrs:
            if name in ('src', 'href') and value:
                self.refs.append(value)


def asset_refs(html):
    """Return the local files a page loads, as paths relative to the UI root."""
    parser = _AssetRefs()
    parser.feed(html)
    local = []
    for ref in parser.refs:
        if re.match(r'^[a-z][a-z0-9+.-]*:|^//|^#', ref, re.I):
            continue  # external URL, protocol-relative URL or fragment
        path = ref.split('#', 1)[0].split('?', 1)[0]
        while path.startswith('./'):
            path = path[2:]
        path = path.lstrip('/')
        if path:
            local.append(path)
    return local


def ui_problems(names, read, prefix, pages):
    """Check that each page is present and every local file it loads is beside it."""
    problems, assets = [], set()
    for page in pages:
        name = prefix + page
        if name not in names:
            problems.append(f'missing UI page {name}')
            continue
        for ref in asset_refs(read(name).decode('utf-8', 'replace')):
            assets.add(ref)
            if prefix + ref not in names:
                problems.append(f'{name} loads {ref}, which is not in the archive')
    if pages and not any(ref.endswith('.js') for ref in assets) and not problems:
        problems.append(f'{prefix}index.html loads no JavaScript: the UI build looks empty')
    return problems, len(assets)


def forbidden_problems(names):
    problems = []
    for name in sorted(names):
        for pattern, what in FORBIDDEN:
            if pattern.search(name):
                problems.append(f'{name} is {what} and must not ship')
                break
    return problems


def source_files(root):
    """Files under the checkout's backend/ package that the archive must carry."""
    root = Path(root)
    files = []
    for path in sorted((root / 'backend').rglob('*')):
        rel = path.relative_to(root).as_posix()
        if path.is_file() and not SKIP_SOURCE.search(rel):
            files.append(rel)
    return files


def ui_pages(root):
    """The HTML pages Vite builds: one per *.html in frontend/, or index.html alone."""
    if root is not None:
        pages = sorted(p.name for p in (Path(root) / 'frontend').glob('*.html'))
        if pages:
            return pages
    return ['index.html']


def _metadata(text):
    fields = {}
    for line in text.splitlines():
        if not line.strip():
            break  # the body (long description) follows the first blank line
        key, sep, value = line.partition(':')
        if sep and key not in fields:
            fields[key.strip()] = value.strip()
    return fields


def console_scripts(text):
    """Return the [console_scripts] section of an entry_points.txt as a dict."""
    parser = configparser.ConfigParser(delimiters=('=',), interpolation=None)
    parser.optionxform = str
    try:
        parser.read_string(text)
    except configparser.Error:
        return {}
    return dict(parser['console_scripts']) if parser.has_section('console_scripts') else {}


def _normalize(name):
    return re.sub(r'[-_.]+', '_', name).lower()


def check_wheel(path, *, source=None, ui=True):
    """Return (problems, summary) for a wheel file."""
    path = Path(path)
    try:
        archive = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile) as exc:
        return [f'cannot read wheel: {exc}'], ''
    with archive:
        names = {n for n in archive.namelist() if not n.endswith('/')}
        problems = []
        parts = path.name[:-len('.whl')].split('-') if path.name.endswith('.whl') else []
        if len(parts) < 5:
            problems.append(f'{path.name} is not a wheel file name (name-version-python-abi-platform.whl)')
            file_name = file_version = None
        else:
            file_name, file_version = parts[0], parts[1]
        infos = sorted({n.split('/', 1)[0] for n in names if n.split('/', 1)[0].endswith('.dist-info')})
        if len(infos) != 1:
            problems.append(f'expected one .dist-info directory, found {len(infos) or "none"}')
            return problems, ''
        info = infos[0]
        if f'{info}/METADATA' not in names:
            problems.append(f'missing {info}/METADATA')
            meta = {}
        else:
            meta = _metadata(archive.read(f'{info}/METADATA').decode('utf-8', 'replace'))
        if meta and _normalize(meta.get('Name', '')) != _normalize(PROJECT):
            problems.append(f'METADATA Name is {meta.get("Name")!r}, expected {PROJECT!r}')
        if meta and file_version and meta.get('Version') != file_version:
            problems.append(f'METADATA Version {meta.get("Version")!r} does not match the file name version {file_version!r}')
        if file_name and _normalize(file_name) != _normalize(PROJECT):
            problems.append(f'wheel file name starts with {file_name!r}, expected {_normalize(PROJECT)!r}')
        entry = f'{info}/entry_points.txt'
        if console_scripts(archive.read(entry).decode('utf-8', 'replace') if entry in names else '') \
                .get(SCRIPT_NAME) != SCRIPT_TARGET:
            problems.append(f'entry point "{SCRIPT_NAME} = {SCRIPT_TARGET}" missing from {entry}')
        top = sorted({n.split('/', 1)[0] for n in names} - {info})
        if top != ['backend']:
            problems.append(f'top-level entries should be backend/ and {info}/ only, found {", ".join(top) or "none"}')
        for required in ('backend/__init__.py', 'backend/cli.py'):
            if required not in names:
                problems.append(f'missing {required}')
        if source is not None:
            problems += [f'{name} is in the checkout but not in the wheel' for name in source_files(source)
                         if name not in names]
        asset_count = 0
        if ui:
            found, asset_count = ui_problems(names, archive.read, UI_PREFIX, ui_pages(source))
            problems += found
        problems += forbidden_problems(names)
    ui_note = f'UI with {asset_count} assets' if ui else 'UI not required'
    return problems, f'{len(names)} files, {ui_note}'


def check_sdist(path, *, source=None, ui=True):
    """Return (problems, summary) for an sdist (.tar.gz) file."""
    path = Path(path)
    try:
        archive = tarfile.open(path, 'r:gz')
    except (OSError, tarfile.TarError) as exc:
        return [f'cannot read sdist: {exc}'], ''
    with archive:
        members = {m.name: m for m in archive.getmembers() if m.isfile()}
        tops = {PurePosixPath(name).parts[0] for name in members}
        if len(tops) != 1:
            return [f'expected one top-level directory, found {len(tops) or "none"}'], ''
        top = tops.pop()
        names = {name[len(top) + 1:] for name in members}
        problems = [f'missing {name}: setup.py cannot build a wheel without it' if name == 'tools/bundle_ui.py'
                    else f'missing {name}' for name in SDIST_REQUIRED if name not in names]
        if 'frontend/package.json' in names:
            problems.append('frontend/package.json is in the sdist: installing it would run npm instead of '
                            'keeping the prebuilt UI')

        def read(name):
            return archive.extractfile(members[f'{top}/{name}']).read()

        if source is not None:
            problems += [f'{name} is in the checkout but not in the sdist' for name in source_files(source)
                         if name not in names]
        asset_count = 0
        if ui:
            found, asset_count = ui_problems(names, read, UI_PREFIX, ui_pages(source))
            problems += [f'{p} (an install without Node would have no UI)' for p in found]
        problems += forbidden_problems(names)
    ui_note = f'prebuilt UI with {asset_count} assets' if ui else 'UI not required'
    return problems, f'{len(names)} files, {ui_note}'


def check(path, *, source=None, ui=True):
    name = Path(path).name
    if name.endswith('.whl'):
        return check_wheel(path, source=source, ui=ui)
    if name.endswith('.tar.gz'):
        return check_sdist(path, source=source, ui=ui)
    return [f'{name}: not a .whl or .tar.gz file'], ''


def main(argv=None, out=sys.stdout):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('files', nargs='+', help='wheel (.whl) and sdist (.tar.gz) files')
    parser.add_argument('--source', default=None,
                        help='checkout root: every file under its backend/ must be packaged, and '
                             'frontend/*.html names the UI pages to look for')
    parser.add_argument('--no-ui', action='store_true', help='accept a build without the UI (API-only)')
    args = parser.parse_args(argv)
    failed = False
    for file in args.files:
        problems, summary = check(file, source=args.source, ui=not args.no_ui)
        if problems:
            failed = True
            print(f'FAIL {file}', file=out)
            for problem in problems:
                print(f'  - {problem}', file=out)
        else:
            print(f'ok   {file} ({summary})', file=out)
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
