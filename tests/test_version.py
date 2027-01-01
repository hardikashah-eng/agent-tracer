"""One version story: every surface reports pyproject.toml's [project] version, and the CHANGELOG lists it."""
import json
import re
from pathlib import Path

import pytest

from backend import cli, trace_mcp, version as version_mod
from backend.hil import mcp_server as hil_mcp
from backend.version import __version__, pyproject_version, to_semver

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT_TEXT = (ROOT / 'pyproject.toml').read_text(encoding='utf-8')
DECLARED = re.search(r'^\[project\][^\[]*?^version\s*=\s*"([^"]+)"', PYPROJECT_TEXT, re.M | re.S).group(1)


def test_runtime_version_is_the_one_in_pyproject():
    assert __version__ == DECLARED
    assert pyproject_version() == DECLARED


def test_cli_version_flag(capsys):
    with pytest.raises(SystemExit) as stop:
        cli.build_parser().parse_args(['--version'])
    assert stop.value.code == 0
    assert capsys.readouterr().out.strip() == f'agent-tracer {DECLARED}'
    assert cli.version() == DECLARED


def test_mcp_servers_report_the_package_version():
    init = {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {}}
    assert trace_mcp.handle(init, None)['result']['serverInfo']['version'] == DECLARED
    assert hil_mcp.handle(init)['result']['serverInfo']['version'] == DECLARED


def test_api_version_endpoint_and_openapi():
    pytest.importorskip('fastapi')
    pytest.importorskip('httpx')
    from fastapi.testclient import TestClient

    from backend.main import app
    client = TestClient(app)
    assert client.get('/api/version').json() == {'name': 'agent-tracer', 'version': DECLARED}
    assert app.version == DECLARED
    assert client.get('/openapi.json').json()['info']['version'] == DECLARED


def test_ui_reads_the_server_version_and_npm_metadata_agrees():
    sources = {p.name: p.read_text(encoding='utf-8') for p in (ROOT / 'frontend' / 'src').glob('*.js*')}
    hard_coded = [name for name, text in sources.items()
                  if re.search(r'Agent Tracer v?\d+\.\d+', text, re.I) and not name.endswith('.test.js')]
    assert hard_coded == []
    assert '<AppVersion/>' in sources['main.jsx']
    assert "'/api/version'" in sources['version.js']
    npm = to_semver(DECLARED)
    assert json.loads((ROOT / 'frontend' / 'package.json').read_text())['version'] == npm
    lock = json.loads((ROOT / 'frontend' / 'package-lock.json').read_text())
    assert lock['version'] == npm and lock['packages']['']['version'] == npm


def test_changelog_lists_releases_and_the_current_version():
    text = (ROOT / 'CHANGELOG.md').read_text(encoding='utf-8')
    headings = re.findall(r'^## \[([^\]]+)\]', text, re.M)
    assert headings[0] == 'Unreleased'
    released = headings[1:]
    assert released, 'CHANGELOG lists no past releases'
    assert len(set(released)) == len(released)
    key = [tuple(int(part) for part in v.split('.')) for v in released]
    assert key == sorted(key, reverse=True), 'releases must be newest first'
    release = re.match(r'\d+\.\d+\.\d+', DECLARED).group(0)
    if release == DECLARED:  # a final release must have its own section
        assert DECLARED in released
    else:  # a pre-release is still Unreleased and must not be listed as shipped
        assert release not in released
        unreleased = text.split('## [Unreleased]', 1)[1].split('\n## [', 1)[0]
        assert release in unreleased, f'the Unreleased section should say it becomes {release}'


def test_readme_headings_name_features_not_versions():
    headings = [line for line in (ROOT / 'README.md').read_text(encoding='utf-8').splitlines() if line.startswith('#')]
    assert [h for h in headings if re.search(r'\bv\d+\.\d+', h)] == []
    assert 'CHANGELOG.md' in (ROOT / 'README.md').read_text(encoding='utf-8')


def test_python310_fallback_parser_reads_only_the_project_table(tmp_path, monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_tomllib(name, *args, **kwargs):
        if name == 'tomllib':
            raise ModuleNotFoundError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', no_tomllib)
    path = tmp_path / 'pyproject.toml'
    path.write_text('[tool.x]\nversion = "9.9.9"\n\n[project]\nname = "agent-tracer"  # dist\n'
                    "version = '3.1.0rc2'\n\n[tool.y]\nversion = \"0\"\n", encoding='utf-8')
    assert version_mod.pyproject_version(path) == '3.1.0rc2'
    assert version_mod.pyproject_version(ROOT / 'pyproject.toml') == DECLARED


def test_other_projects_pyproject_and_missing_file_are_ignored(tmp_path):
    other = tmp_path / 'pyproject.toml'
    other.write_text('[project]\nname = "something-else"\nversion = "7.0.0"\n', encoding='utf-8')
    assert version_mod.pyproject_version(other) is None
    assert version_mod.pyproject_version(tmp_path / 'absent.toml') is None


def test_installed_metadata_answers_outside_a_checkout(monkeypatch, tmp_path):
    monkeypatch.setattr(version_mod, 'PYPROJECT', tmp_path / 'absent.toml')
    monkeypatch.setattr(version_mod, 'dist_version', lambda name: '2.0.0')
    assert version_mod.get_version() == '2.0.0'

    def missing(name):
        raise version_mod.PackageNotFoundError(name)

    monkeypatch.setattr(version_mod, 'dist_version', missing)
    assert version_mod.get_version() == version_mod.UNKNOWN


@pytest.mark.parametrize('pep440, semver', [
    ('2.0.0', '2.0.0'), ('2.0.0.dev0', '2.0.0-dev.0'), ('2.0.0rc1', '2.0.0-rc.1'),
    ('2.0.0b2', '2.0.0-beta.2'), ('2.0.0a1.dev3', '2.0.0-alpha.1.dev.3'),
])
def test_to_semver(pep440, semver):
    assert to_semver(pep440) == semver


def test_to_semver_rejects_what_npm_cannot_express():
    with pytest.raises(ValueError):
        to_semver('2.0')
