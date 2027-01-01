"""agent-tracer's version, from one place: `[project] version` in pyproject.toml.

Every surface reads `__version__` from here: `agent-tracer --version`, the API (`GET /api/version` and
the OpenAPI document), the UI footer (which asks the API), and the MCP servers' `serverInfo`.

- In a source checkout, pyproject.toml sits next to the `backend` package and is read directly, so an
  editable install never reports a stale version after pyproject.toml changes.
- In an installed wheel there is no pyproject.toml beside the package; the installed distribution's
  metadata, which setuptools wrote from pyproject.toml at build time, answers instead.
"""
from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version as dist_version
from pathlib import Path

DIST = 'agent-tracer'
PYPROJECT = Path(__file__).resolve().parent.parent / 'pyproject.toml'
UNKNOWN = '0+unknown'

_TABLE = re.compile(r'^\s*\[([^\[\]]+)\]\s*(#.*)?$')
_KEY = re.compile(r'''^\s*(name|version)\s*=\s*(["'])([^"']*)\2\s*(#.*)?$''')


def _project_table(text: str) -> dict:
    try:
        import tomllib
    except ModuleNotFoundError:  # Python 3.10: read the two keys we need from the [project] table
        project, inside = {}, False
        for line in text.splitlines():
            table = _TABLE.match(line)
            if table:
                inside = table.group(1).strip() == 'project'
                continue
            key = _KEY.match(line) if inside else None
            if key:
                project[key.group(1)] = key.group(3)
        return project
    try:
        return tomllib.loads(text).get('project') or {}
    except tomllib.TOMLDecodeError:
        return {}


def pyproject_version(path: Path | None = None) -> str | None:
    """The version pyproject.toml declares, or None when the file is absent or is another project's."""
    try:
        text = Path(PYPROJECT if path is None else path).read_text(encoding='utf-8')
    except OSError:
        return None
    project = _project_table(text)
    if project.get('name') != DIST or not isinstance(project.get('version'), str):
        return None
    return project['version'] or None


def installed_version() -> str | None:
    try:
        return dist_version(DIST)
    except PackageNotFoundError:
        return None


def get_version() -> str:
    return pyproject_version() or installed_version() or UNKNOWN


_SEMVER_PRE = {'a': 'alpha', 'b': 'beta', 'rc': 'rc', 'dev': 'dev'}
_PEP440 = re.compile(r'^(\d+\.\d+\.\d+)(?:\.?(a|b|rc|dev)(\d+))?(?:\.dev(\d+))?$')


def to_semver(version: str) -> str:
    """PEP 440 to the SemVer form npm accepts: 2.0.0.dev0 -> 2.0.0-dev.0, 2.0.0rc1 -> 2.0.0-rc.1."""
    match = _PEP440.match(version)
    if not match:
        raise ValueError(f'not a X.Y.Z[{{a|b|rc|.dev}}N] version: {version!r}')
    release, kind, number, dev = match.groups()
    pre = [f'{_SEMVER_PRE[kind]}.{number}'] if kind else []
    if dev is not None:
        pre.append(f'dev.{dev}')
    return release + ('-' + '.'.join(pre) if pre else '')


__version__ = get_version()
