"""Docker image (TRC-09, image part): static checks of the Dockerfile and compose file, the image's
command against the real CLI, and the CI smoke script against a stub server.

Building and running the image happens in .github/workflows/docker.yml; these tests run anywhere,
with no Docker daemon and no FastAPI.
"""
import io
import json
import re
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from backend import cli

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'tools'))
import docker_smoke  # noqa: E402


def dockerfile_instructions():
    """(instruction, argument) pairs with comments dropped and continuation lines joined."""
    text = (ROOT / 'Dockerfile').read_text(encoding='utf-8')
    logical, buf = [], ''
    for line in text.splitlines():
        if not buf and (not line.strip() or line.lstrip().startswith('#')):
            continue
        if line.rstrip().endswith('\\'):
            buf += line.rstrip()[:-1] + ' '
            continue
        logical.append(buf + line)
        buf = ''
    pairs = []
    for line in logical:
        word, _, rest = line.strip().partition(' ')
        pairs.append((word.upper(), rest.strip()))
    return pairs


def runtime_stage():
    stages, current = {}, None
    for word, rest in dockerfile_instructions():
        if word == 'FROM':
            match = re.search(r'\bAS\s+(\S+)$', rest, re.I)
            current = match.group(1) if match else rest
            stages[current] = []
        elif current is not None:
            stages[current].append((word, rest))
    return stages


def exec_form(rest):
    value = json.loads(rest)
    assert isinstance(value, list) and all(isinstance(v, str) for v in value), rest
    return value


def env_of(instructions):
    env = {}
    for word, rest in instructions:
        if word == 'ENV':
            for key, value in re.findall(r'(\w+)=(\S+)', rest):
                env[key] = value
    return env


def test_three_stages_and_the_runtime_is_last():
    stages = runtime_stage()
    assert list(stages) == ['ui', 'wheel', 'runtime']


def test_wheel_stage_bundles_the_ui_and_fails_without_it():
    wheel = runtime_stage()['wheel']
    copies = [rest for word, rest in wheel if word == 'COPY']
    assert '--from=ui /src/frontend/dist/ backend/ui/' in copies
    assert env_of(wheel).get('AGENT_TRACER_SKIP_UI_BUILD') == '1'
    run = ' '.join(rest for word, rest in wheel if word == 'RUN')
    assert 'pip wheel' in run and 'backend/ui/index.html' in run


def test_runtime_runs_as_non_root_with_traces_on_the_volume():
    runtime = runtime_stage()['runtime']
    users = [rest for word, rest in runtime if word == 'USER']
    assert users and users[-1] not in ('root', '0')
    env = env_of(runtime)
    assert env['AGENT_TRACER_HOME'] == '/data'
    assert env['AGENT_TRACER_DB'].startswith('/data/')
    volumes = [exec_form(rest) for word, rest in runtime if word == 'VOLUME']
    assert ['/data'] in volumes
    # No source tree, Node or build tools in the final image: only the wheel is copied in.
    copies = [rest for word, rest in runtime if word == 'COPY']
    assert copies == ['--from=wheel /dist/ /tmp/dist/']


def test_command_port_matches_expose_and_health_check():
    runtime = runtime_stage()['runtime']
    entry = exec_form(next(rest for word, rest in runtime if word == 'ENTRYPOINT'))
    cmd = exec_form(next(rest for word, rest in runtime if word == 'CMD'))
    assert entry == ['agent-tracer']
    port = cmd[cmd.index('--port') + 1]
    assert f'EXPOSE {port}' in [f'{w} {r}' for w, r in runtime]
    health = next(rest for word, rest in runtime if word == 'HEALTHCHECK')
    assert f'http://127.0.0.1:{port}/' in health


def test_image_command_passes_the_real_cli(tmp_path):
    runtime = runtime_stage()['runtime']
    cmd = exec_form(next(rest for word, rest in runtime if word == 'CMD'))
    env = {'AGENT_TRACER_HOME': str(tmp_path), 'AGENT_TRACER_DB': str(tmp_path / 'agent-tracer.sqlite3'),
           'AGENT_TRACER_UI_DIR': str(tmp_path / 'no-ui')}
    calls = []
    code = cli.main(cmd, run=lambda *a, **k: calls.append((a, k)), opener=lambda url: None,
                    free=lambda host, port: True, env=env)
    assert code == 0
    (target,), kwargs = calls[0]
    assert target == 'backend.main:app'
    assert kwargs['host'] == '0.0.0.0' and kwargs['port'] == 8000
    # The image's AGENT_TRACER_DB is kept, not replaced by the per-user default.
    assert env['AGENT_TRACER_DB'] == str(tmp_path / 'agent-tracer.sqlite3')


def test_remote_bind_without_the_flag_is_still_refused(tmp_path):
    with pytest.raises(SystemExit, match='no authentication'):
        cli.main(['serve', '--host', '0.0.0.0'], run=lambda *a, **k: None, free=lambda h, p: True,
                 env={'AGENT_TRACER_DB': ':memory:'})


def test_dockerignore_keeps_local_state_and_secrets_out():
    patterns = {line.strip() for line in (ROOT / '.dockerignore').read_text(encoding='utf-8').splitlines()
                if line.strip() and not line.startswith('#')}
    for needed in ('.git', '.env', 'data/', '*.sqlite3', 'frontend/node_modules/', 'backend/ui/'):
        assert needed in patterns, needed
    # The build needs these, so they must not be ignored.
    for kept in ('frontend/', 'backend/', 'tools/', 'README.md', 'pyproject.toml', 'setup.py'):
        assert kept not in patterns, kept


def test_compose_publishes_on_loopback_only():
    text = (ROOT / 'compose.yaml').read_text(encoding='utf-8')
    published = re.findall(r'^\s*-\s*"([^"]+:\d+:\d+)"\s*$', text, re.M)
    assert published == ['127.0.0.1:8000:8000']
    assert 'agent-tracer-data:/data' in text


def test_workflow_uses_flags_the_smoke_script_has():
    workflow = (ROOT / '.github' / 'workflows' / 'docker.yml').read_text(encoding='utf-8')
    assert 'docker push' not in workflow
    assert 'permissions:\n  contents: read' in workflow
    for flag in re.findall(r'docker_smoke\.py[^\n]*', workflow):
        for option in re.findall(r'--[a-z-]+', flag):
            assert option in ('--url', '--token', '--expect-session'), option


# --- smoke script against a stub server ---------------------------------------------------------

class StubTracer:
    def __init__(self, *, ui=True, token='t0k', lose_events=False):
        self.ui, self.token, self.lose_events = ui, token, lose_events
        self.sessions, self.restored = {}, False

    def restart(self):
        self.restored = True


def make_handler(state):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, status, body, content_type='application/json'):
            raw = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == '/':
                if state.ui:
                    return self._send(200, b'<!doctype html><div id="root"></div>', 'text/html; charset=utf-8')
                return self._send(200, {'message': 'UI not built'})
            match = re.fullmatch(r'/api/sessions/(\w+)', self.path)
            if match and match.group(1) in state.sessions:
                sid = match.group(1)
                events = [] if (state.lose_events and state.restored) else state.sessions[sid]
                return self._send(200, {'id': sid, 'events': events, 'restored': state.restored})
            return self._send(404, {'detail': 'Session not found'})

        def do_POST(self):
            length = int(self.headers.get('Content-Length') or 0)
            body = json.loads(self.rfile.read(length) or b'{}')
            if self.headers.get('X-Tracer-Token') != state.token:
                return self._send(401, {'detail': 'token'})
            if self.path == '/api/external/sessions':
                sid = f's{len(state.sessions) + 1}'
                state.sessions[sid] = []
                return self._send(200, {'id': sid, 'mode': 'telemetry-only'})
            match = re.fullmatch(r'/api/external/sessions/(\w+)/events', self.path)
            if match and match.group(1) in state.sessions:
                state.sessions[match.group(1)].append({'kind': body['kind'], 'name': body['name']})
                return self._send(200, {'seq': 1})
            return self._send(404, {'detail': 'nope'})
    return Handler


@pytest.fixture
def stub():
    servers = []

    def start(**kwargs):
        state = StubTracer(**kwargs)
        server = ThreadingHTTPServer(('127.0.0.1', 0), make_handler(state))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return state, f'http://127.0.0.1:{server.server_address[1]}'
    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def run_smoke(argv):
    out, err = io.StringIO(), io.StringIO()
    code = docker_smoke.main(argv, out=out, err=err)
    return code, out.getvalue().strip(), err.getvalue()


def test_smoke_records_then_finds_the_session_after_restart(stub):
    state, url = stub()
    code, sid, err = run_smoke(['--url', url, '--token', 't0k', '--timeout', '5'])
    assert code == 0, err
    assert sid in state.sessions and state.sessions[sid][0]['name'] == docker_smoke.EVENT_NAME
    state.restart()
    code, _, err = run_smoke(['--url', url, '--expect-session', sid, '--timeout', '5'])
    assert code == 0, err


def test_smoke_fails_when_the_session_was_not_restored(stub):
    state, url = stub()
    _, sid, _ = run_smoke(['--url', url, '--token', 't0k'])
    code, _, err = run_smoke(['--url', url, '--expect-session', sid])
    assert code == 1 and 'not restored' in err


def test_smoke_fails_when_events_are_lost(stub):
    state, url = stub(lose_events=True)
    _, sid, _ = run_smoke(['--url', url, '--token', 't0k'])
    state.restart()
    code, _, err = run_smoke(['--url', url, '--expect-session', sid])
    assert code == 1 and 'lost its events' in err


def test_smoke_requires_the_built_ui_unless_told_not_to(stub):
    _, url = stub(ui=False)
    code, _, err = run_smoke(['--url', url, '--token', 't0k'])
    assert code == 1 and 'built UI' in err
    code, sid, err = run_smoke(['--url', url, '--token', 't0k', '--no-ui'])
    assert code == 0 and sid, err


def test_smoke_reports_a_rejected_token(stub):
    _, url = stub(token='right')
    code, _, err = run_smoke(['--url', url, '--token', 'wrong'])
    assert code == 1 and 'HTTP 401' in err


def test_smoke_gives_up_when_nothing_answers():
    ticks = iter(range(100))
    with pytest.raises(docker_smoke.SmokeError, match='not up after'):
        docker_smoke.wait_until_up('http://127.0.0.1:9', timeout=3, clock=lambda: next(ticks), sleep=lambda s: None)


def test_smoke_needs_something_to_do():
    with pytest.raises(SystemExit):
        docker_smoke.main(['--url', 'http://127.0.0.1:9'], out=io.StringIO(), err=io.StringIO())
