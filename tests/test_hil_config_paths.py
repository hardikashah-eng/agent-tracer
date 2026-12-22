"""AGENT_HIL_CONFIG paths resolve against the project directory, not the process cwd.

No FastAPI imports: backend.hil is stdlib-only.
"""
import json

import pytest

from backend.hil.__main__ import main as cli
from backend.hil.config import HilError, load_project


def write(path, **cfg):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({'perf_manifest': 'perf/manifest.json', **cfg}))
    return path


@pytest.fixture
def dirs(tmp_path, monkeypatch):
    proj, elsewhere = tmp_path / 'proj', tmp_path / 'elsewhere'
    proj.mkdir()
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)  # the process cwd is not the project
    return proj, elsewhere


def test_relative_config_is_found_under_the_cwd_argument(dirs):
    proj, _ = dirs
    write(proj / 'c.json', base_ref='proj-ref')
    project = load_project(proj, env={'AGENT_HIL_CONFIG': 'c.json'})
    assert project.root == proj.resolve()
    assert project.config['base_ref'] == 'proj-ref'


def test_relative_config_in_a_subdirectory_sets_root_to_its_folder(dirs):
    proj, _ = dirs
    write(proj / 'ci' / 'hil.json')
    project = load_project(str(proj), env={'AGENT_HIL_CONFIG': 'ci/hil.json'})
    assert project.root == (proj / 'ci').resolve()


def test_same_named_file_in_the_process_cwd_is_not_picked_up(dirs):
    proj, elsewhere = dirs
    write(proj / 'c.json', base_ref='proj-ref')
    write(elsewhere / 'c.json', base_ref='wrong-project')
    project = load_project(proj, env={'AGENT_HIL_CONFIG': 'c.json'})
    assert project.config['base_ref'] == 'proj-ref'
    assert project.root == proj.resolve()


def test_missing_relative_config_names_the_resolved_path(dirs):
    proj, _ = dirs
    with pytest.raises(HilError) as exc:
        load_project(proj, env={'AGENT_HIL_CONFIG': 'c.json'})
    assert str(proj.resolve() / 'c.json') in str(exc.value)


def test_absolute_config_and_no_cwd_behave_as_before(dirs):
    proj, elsewhere = dirs
    cfg = write(proj / 'abs.json', base_ref='abs')
    assert load_project(elsewhere, env={'AGENT_HIL_CONFIG': str(cfg)}).config['base_ref'] == 'abs'
    write(elsewhere / 'here.json', base_ref='here')
    project = load_project(None, env={'AGENT_HIL_CONFIG': 'here.json'})
    assert project.config['base_ref'] == 'here' and project.root == elsewhere.resolve()


def test_home_relative_config_is_expanded(dirs, monkeypatch):
    proj, elsewhere = dirs
    monkeypatch.setenv('HOME', str(elsewhere))
    write(elsewhere / 'home.json', base_ref='home')
    assert load_project(proj, env={'AGENT_HIL_CONFIG': '~/home.json'}).config['base_ref'] == 'home'


def test_cli_cwd_flag_finds_relative_config(dirs, monkeypatch, capsys):
    proj, _ = dirs
    write(proj / 'c.json')
    monkeypatch.setenv('AGENT_HIL_CONFIG', 'c.json')
    code = cli(['--json', '--cwd', str(proj), 'status'])
    out = capsys.readouterr().out
    assert 'No HIL config' not in out
    assert code == 0


def test_mcp_server_project_env_finds_relative_config(dirs, monkeypatch):
    from backend.hil.mcp_server import call_tool
    proj, _ = dirs
    write(proj / 'c.json')
    monkeypatch.setenv('AGENT_HIL_CONFIG', 'c.json')
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(proj))
    out = call_tool('hil_status', {})
    assert 'No HIL config' not in json.dumps(out)
    assert (proj / '.hil').is_dir()  # state lives next to the config, in the project
