"""One-command launcher: argument handling, safe defaults, port choice and UI discovery."""
import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import cli
from backend.ui_assets import find_ui_dir

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'tools'))
import bundle_ui  # noqa: E402


def run_cli(argv, env, free=lambda host, port: True):
    calls, opened = [], []
    code = cli.main(argv, run=lambda *a, **k: calls.append((a, k)), opener=opened.append, free=free, env=env)
    return code, calls, opened


def test_serve_defaults_to_loopback_and_per_user_store(tmp_path):
    env = {'AGENT_TRACER_HOME': str(tmp_path / 'home')}
    code, calls, _ = run_cli(['serve'], env)
    assert code == 0
    (target,), kwargs = calls[0]
    assert target == 'backend.main:app'
    assert kwargs['host'] == '127.0.0.1' and kwargs['port'] == 8000
    assert env['AGENT_TRACER_DB'] == str(tmp_path / 'home' / 'agent-tracer.sqlite3')
    assert (tmp_path / 'home').is_dir()


def test_explicit_db_wins_and_existing_env_is_kept(tmp_path):
    env = {}
    run_cli(['serve', '--db', str(tmp_path / 'x' / 't.sqlite3')], env)
    assert env['AGENT_TRACER_DB'] == str(tmp_path / 'x' / 't.sqlite3')
    env = {'AGENT_TRACER_DB': ':memory:'}
    run_cli(['serve'], env)
    assert env['AGENT_TRACER_DB'] == ':memory:'


@pytest.mark.parametrize('host', ['0.0.0.0', '192.168.1.5', 'example.com', '::'])
def test_non_loopback_host_requires_opt_in(host):
    with pytest.raises(SystemExit, match='no authentication'):
        run_cli(['serve', '--host', host], {'AGENT_TRACER_DB': ':memory:'})
    code, calls, _ = run_cli(['serve', '--host', host, '--allow-remote'], {'AGENT_TRACER_DB': ':memory:'})
    assert code == 0 and calls[0][1]['host'] == host


@pytest.mark.parametrize('host', ['127.0.0.1', 'localhost', '::1', '127.0.0.2'])
def test_loopback_hosts(host):
    assert cli.is_loopback(host)


def test_default_port_steps_to_next_free_one():
    busy = {8000, 8001}
    assert cli.choose_port('127.0.0.1', None, lambda h, p: p not in busy) == 8002


def test_explicit_busy_port_fails_clearly():
    with pytest.raises(SystemExit, match='port 9000'):
        cli.choose_port('127.0.0.1', 9000, lambda h, p: False)


def test_no_free_port_in_range_fails():
    with pytest.raises(SystemExit, match='no free port'):
        cli.choose_port('127.0.0.1', None, lambda h, p: False)


def test_port_free_detects_a_bound_socket():
    import socket
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        sock.listen()
        assert not cli.port_free('127.0.0.1', sock.getsockname()[1])


def test_open_launches_browser_once_server_accepts(monkeypatch):
    started = []
    monkeypatch.setattr(cli.threading, 'Thread', lambda target, args, kwargs, daemon: SimpleNamespace(
        start=lambda: started.append((target, args, kwargs))))
    run_cli(['open', '--port', '8123'], {'AGENT_TRACER_DB': ':memory:'})
    target, args, _ = started[0]
    assert target is cli.wait_then_open and args == ('http://localhost:8123/', '127.0.0.1', 8123)
    started.clear()
    run_cli(['open', '--no-browser'], {'AGENT_TRACER_DB': ':memory:'})
    run_cli(['serve'], {'AGENT_TRACER_DB': ':memory:'})
    assert started == []


def test_wait_then_open_polls_until_connect():
    attempts, opened = [], []

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *exc): return False

    def connect(addr, timeout):
        attempts.append(addr)
        if len(attempts) < 3:
            raise OSError('refused')
        return Conn()

    assert cli.wait_then_open('http://localhost:1/', 'localhost', 1, opener=opened.append, connect=connect)
    assert opened == ['http://localhost:1/'] and len(attempts) == 3


def test_wait_then_open_gives_up():
    def refuse(addr, timeout):
        raise OSError('refused')
    assert not cli.wait_then_open('u', 'h', 1, opener=pytest.fail, timeout=0.05, connect=refuse)


def test_version_flag(capsys):
    with pytest.raises(SystemExit) as exc:
        cli.main(['--version'], run=pytest.fail)
    assert exc.value.code == 0
    assert capsys.readouterr().out.startswith('agent-tracer ')


def test_find_ui_dir_order(tmp_path, monkeypatch):
    explicit, packaged, repo = tmp_path / 'explicit', tmp_path / 'pkg', tmp_path / 'repo'
    monkeypatch.setattr('backend.ui_assets.PACKAGE_UI', packaged)
    monkeypatch.setattr('backend.ui_assets.REPO_DIST', repo)
    assert find_ui_dir({}) is None
    repo.mkdir(); (repo / 'index.html').write_text('repo')
    assert find_ui_dir({}) == repo
    packaged.mkdir(); (packaged / 'index.html').write_text('pkg')
    assert find_ui_dir({}) == packaged
    explicit.mkdir(); (explicit / 'index.html').write_text('x')
    assert find_ui_dir({'AGENT_TRACER_UI_DIR': str(explicit)}) == explicit
    assert find_ui_dir({'AGENT_TRACER_UI_DIR': str(tmp_path / 'missing')}) is None


def test_app_serves_bundled_ui_and_api_from_one_process(tmp_path, monkeypatch):
    ui = tmp_path / 'ui'
    (ui / 'assets').mkdir(parents=True)
    (ui / 'index.html').write_text('<html>agent-tracer ui</html>')
    (ui / 'sidecar.html').write_text('<html>sidecar</html>')
    (ui / 'assets' / 'app.js').write_text('console.log(1)')
    monkeypatch.setenv('AGENT_TRACER_UI_DIR', str(ui))
    import backend.main
    main = importlib.reload(backend.main)
    try:
        client = TestClient(main.app)
        assert 'agent-tracer ui' in client.get('/').text
        assert 'sidecar' in client.get('/sidecar.html').text
        assert client.get('/assets/app.js').status_code == 200
        assert client.get('/api/sessions').status_code == 200
    finally:
        monkeypatch.delenv('AGENT_TRACER_UI_DIR')
        importlib.reload(backend.main)


def test_app_without_ui_explains_how_to_build(tmp_path, monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_UI_DIR', str(tmp_path / 'none'))
    import backend.main
    main = importlib.reload(backend.main)
    try:
        body = TestClient(main.app).get('/').json()
        assert 'bundle_ui' in body['message']
    finally:
        monkeypatch.delenv('AGENT_TRACER_UI_DIR')
        importlib.reload(backend.main)


def make_frontend(root, built=True):
    fe = root / 'frontend'
    (fe / 'src').mkdir(parents=True)
    (fe / 'package.json').write_text('{}')
    (fe / 'src' / 'main.jsx').write_text('x')
    if built:
        (fe / 'dist').mkdir()
        (fe / 'dist' / 'index.html').write_text('built')
    return fe


def test_bundle_copies_fresh_dist_without_npm(tmp_path):
    make_frontend(tmp_path)
    assert bundle_ui.bundle_ui(tmp_path, run=pytest.fail, which=lambda n: None) is None
    assert (tmp_path / 'backend' / 'ui' / 'index.html').read_text() == 'built'


def test_bundle_runs_npm_when_dist_is_stale(tmp_path):
    fe = make_frontend(tmp_path, built=False)
    calls = []

    def fake_run(cmd, cwd, check):
        calls.append(cmd[1])
        if cmd[1:] == ['run', 'build']:
            (fe / 'dist').mkdir()
            (fe / 'dist' / 'index.html').write_text('fresh')
        return SimpleNamespace(returncode=0)

    assert bundle_ui.bundle_ui(tmp_path, run=fake_run, which=lambda n: '/usr/bin/npm') is None
    assert calls == ['ci', 'run']
    assert (tmp_path / 'backend' / 'ui' / 'index.html').read_text() == 'fresh'


def test_bundle_without_npm_builds_api_only(tmp_path):
    make_frontend(tmp_path, built=False)
    note = bundle_ui.bundle_ui(tmp_path, run=pytest.fail, which=lambda n: None)
    assert 'API-only' in note and not (tmp_path / 'backend' / 'ui').exists()


def test_bundle_failed_npm_raises(tmp_path):
    make_frontend(tmp_path, built=False)
    with pytest.raises(RuntimeError, match='npm ci failed'):
        bundle_ui.bundle_ui(tmp_path, run=lambda *a, **k: SimpleNamespace(returncode=1), which=lambda n: 'npm')


def test_bundle_from_sdist_without_frontend_keeps_packaged_ui(tmp_path):
    (tmp_path / 'backend' / 'ui').mkdir(parents=True)
    (tmp_path / 'backend' / 'ui' / 'index.html').write_text('shipped')
    assert bundle_ui.bundle_ui(tmp_path, run=pytest.fail) is None
    assert 'API-only' in bundle_ui.bundle_ui(tmp_path / 'empty', run=pytest.fail)
