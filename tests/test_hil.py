import json
import subprocess
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from backend.hil import core
from backend.hil.__main__ import main as cli
from backend.hil.config import HilError, load_project
from backend.hil.hook import run as hook
from backend.hil.mcp_server import handle
from backend.hil.runners import HttpRunner
from backend.hil.workspace import snapshot

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


def write_config(root, **overrides):
    runner = {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0,
              'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}},
              'effects': {'heap_alloc': 0.05}, **overrides.pop('runner', {})}
    cfg = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
           'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05, 'runner': runner, **overrides}
    (root / '.hil.json').write_text(json.dumps(cfg))


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    write_config(tmp_path)
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    return tmp_path


def change(root, line):
    p = root / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('    float out = requested;\n', f'    float out = requested;\n    {line}\n'))


def project(root):
    return load_project(root)


def test_snapshot_is_content_addressed(repo):
    a = snapshot(repo, 'main')
    assert a['diff'] == '' and a['build_id'].startswith('tree-')
    change(repo, 'v.push_back(out);')
    b = snapshot(repo, 'main')
    assert b['build_id'] != a['build_id'] and '+    v.push_back(out);' in b['diff']
    (repo / 'src/brake/new.c').write_text('int x;\n')
    c = snapshot(repo, 'main')
    assert c['build_id'] != b['build_id'] and 'src/brake/new.c' in c['diff']
    (repo / '.hil').mkdir(exist_ok=True)
    (repo / '.hil' / 'junk').write_text('state')
    assert snapshot(repo, 'main')['build_id'] == c['build_id']


def test_config_errors(tmp_path):
    with pytest.raises(HilError):
        load_project(tmp_path)
    (tmp_path / '.hil.json').write_text('{}')
    with pytest.raises(HilError):
        load_project(tmp_path)


def test_not_required_for_plain_change(repo):
    change(repo, 'int unused = 0;')
    out = core.run(project(repo))
    assert out['status'] == 'not_required' and out['code'] == 0
    assert core.gate(project(repo))['satisfied']
    events = [json.loads(line) for line in (repo / '.hil/events.jsonl').read_text().splitlines()]
    assert events[0]['kind'] == 'hil.plan'


def test_regression_fails_then_is_cached_and_fix_passes(repo):
    change(repo, 'v.push_back(out);')
    out = core.run(project(repo))
    assert out['status'] == 'fail' and out['code'] == 1
    assert any(f['rule'] == 'PERF-002' for f in out['findings'])
    assert (repo / '.hil/jobs' / out['job_id'] / 'profile.txt').exists()
    assert 'profile.txt' in out['summary'] and 'Do not edit budgets' in out['summary']
    again = core.run(project(repo))
    assert again['reused'] and again['job_id'] == out['job_id']
    gate = core.gate(project(repo))
    assert not gate['satisfied'] and 'HIL failed' in gate['reason']
    p = repo / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('v.push_back(out);', 'std::lock_guard<std::mutex> g(m);'))
    fixed = core.run(project(repo))
    assert fixed['status'] == 'pass' and fixed['code'] == 0
    assert core.gate(project(repo))['satisfied']
    kinds = [json.loads(line)['kind'] for line in (repo / '.hil/events.jsonl').read_text().splitlines()]
    assert kinds.count('hil.result') == 2 and 'build.completed' in kinds
    cal = json.loads((repo / '.hil/calibration.json').read_text())
    assert cal['patterns']['heap_alloc'] == {'flagged': 1, 'confirmed': 1} and cal['patterns']['lock']['confirmed'] == 0


def test_background_wait_poll_and_status(repo):
    write_config(repo, runner={'polls_until_done': 3})
    change(repo, 'std::lock_guard<std::mutex> g(m);')
    sub = core.run(project(repo), background=True)
    assert sub['status'] == 'submitted' and sub['code'] == 0
    assert core.gate(project(repo))['pending'] == sub['job_id']
    assert core.poll(project(repo))['status'] == 'pending'
    assert core.status(project(repo))['jobs'][0]['status'] in ('queued', 'running')
    assert core.wait(project(repo))['status'] == 'pass'
    assert core.run(project(repo), background=True)['reused']


def test_infra_retry_and_exhaustion(repo):
    write_config(repo, runner={'infra_failures': 1})
    change(repo, 'std::lock_guard<std::mutex> g(m);')
    out = core.run(project(repo))
    assert out['status'] == 'pass' and any('retrying' in n for n in out['notes'])
    write_config(repo, retries=0, calibration=None, runner={'infra_failures': 99})
    change(repo, 'int other = 1; std::lock_guard<std::mutex> h(m2);')
    out = core.run(project(repo))
    assert out['status'] == 'infra_failed' and out['code'] == 5 and 'not a verdict' in out['summary']
    assert not core.gate(project(repo))['satisfied']


def test_build_failure_budget_and_cancel(repo):
    write_config(repo, build={'command': 'echo boom; exit 3'})
    change(repo, 'v.push_back(out);')
    with pytest.raises(HilError) as exc:
        core.run(project(repo))
    assert exc.value.code == 4 and 'boom' in str(exc.value)
    write_config(repo, budget={'jobs_per_session': 1}, runner={'polls_until_done': 5})
    job = core.run(project(repo), background=True)
    assert core.cancel(project(repo), job['job_id'])['status'] == 'cancelled'
    change(repo, 'int z = 2;')
    with pytest.raises(HilError) as exc:
        core.run(project(repo))
    assert exc.value.code == 3 and 'budget' in str(exc.value).lower()


def test_cli(repo, capsys):
    change(repo, 'v.push_back(out);')
    assert cli(['--cwd', str(repo), 'check']) == 0
    assert 'HIL plan: medium' in capsys.readouterr().out
    assert cli(['--cwd', str(repo), 'gate']) == 1
    capsys.readouterr()
    assert cli(['--cwd', str(repo), '--json', 'run']) == 1
    body = json.loads(capsys.readouterr().out)
    assert body['status'] == 'fail' and body['code'] == 1 and body['job_id']
    assert cli(['--cwd', str(repo), 'status']) == 0
    other = repo.parent / 'no-config'
    other.mkdir()
    assert cli(['--cwd', str(other), 'check']) == 2


def test_hooks(repo):
    event = {'cwd': str(repo)}
    change(repo, 'v.push_back(out);')
    assert hook('stop', event)[0] == 2
    assert hook('stop', event)[0] == 2
    code, message = hook('stop', event)
    assert code == 0 and 'NOT cleared' in message
    push = {'cwd': str(repo), 'tool_name': 'Bash', 'tool_input': {'command': 'git push origin feature'}}
    assert hook('pretool', push)[0] == 2
    assert hook('pretool', {**push, 'tool_input': {'command': 'git status'}})[0] == 0
    assert hook('pretool', {'cwd': str(repo), 'tool_name': 'mcp__github__create_pull_request', 'tool_input': {}})[0] == 2
    assert hook('pretool', {'cwd': str(repo), 'tool_name': 'mcp__github__list_pull_requests', 'tool_input': {}})[0] == 0
    p = repo / 'src/brake/torque.c'
    p.write_text(BASE)
    assert hook('pretool', push)[0] == 0
    (repo / '.hil.json').write_text(json.dumps({'perf_manifest': 'missing.json', 'base_ref': 'main'}))
    change(repo, 'v.push_back(out);')
    assert hook('pretool', push)[0] == 2
    assert hook('stop', event)[0] == 0


def test_hooks_ignore_projects_without_config(tmp_path):
    assert hook('stop', {'cwd': str(tmp_path)}) == (0, '')
    assert hook('pretool', {'cwd': str(tmp_path), 'tool_name': 'Bash', 'tool_input': {'command': 'git push'}}) == (0, '')


def test_recorder_posts_to_tracer_and_survives_outage(repo, monkeypatch):
    sent = []

    class Resp:
        def close(self):
            pass

    def fake_urlopen(req, timeout=0):
        sent.append((req.full_url, json.loads(req.data)))
        return Resp()

    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'tok')
    monkeypatch.setenv('AGENT_TRACER_SESSION', 'sess1')
    write_config(repo, calibration=None, tracer={'url': 'http://tracer.local'})
    monkeypatch.setattr(urllib.request, 'urlopen', fake_urlopen)
    change(repo, 'std::lock_guard<std::mutex> g(m);')
    core.run(project(repo))
    assert [k for _, body in sent for k in [body['kind']]] == ['hil.plan', 'build.completed', 'hil.result']
    assert sent[0][0] == 'http://tracer.local/api/external/sessions/sess1/events'

    def down(req, timeout=0):
        raise OSError('connection refused')

    monkeypatch.setattr(urllib.request, 'urlopen', down)
    change(repo, 'int y = 3; std::lock_guard<std::mutex> g2(m2);')
    out = core.run(project(repo))
    assert out['status'] == 'pass' and any('recording failed' in n for n in out['notes'])


def test_mcp_protocol(repo, monkeypatch):
    assert handle({'jsonrpc': '2.0', 'id': 1, 'method': 'initialize', 'params': {'protocolVersion': '2025-06-18'}})['result']['serverInfo']
    assert handle({'jsonrpc': '2.0', 'method': 'notifications/initialized'}) is None
    names = [t['name'] for t in handle({'jsonrpc': '2.0', 'id': 2, 'method': 'tools/list'})['result']['tools']]
    assert names == ['hil_check', 'hil_run', 'hil_wait', 'hil_status', 'hil_cancel', 'hil_suggest', 'hil_gate']
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(repo))
    change(repo, 'v.push_back(out);')
    res = handle({'jsonrpc': '2.0', 'id': 3, 'method': 'tools/call', 'params': {'name': 'hil_run', 'arguments': {}}})['result']
    assert not res['isError'] and 'submitted' in res['content'][0]['text']
    res = handle({'jsonrpc': '2.0', 'id': 4, 'method': 'tools/call', 'params': {'name': 'hil_wait', 'arguments': {'timeout_minutes': 0.05}}})['result']
    assert 'HIL FAIL' in res['content'][0]['text'] and not res['isError']
    (repo.parent / 'nowhere').mkdir()
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(repo.parent / 'nowhere'))
    res = handle({'jsonrpc': '2.0', 'id': 5, 'method': 'tools/call', 'params': {'name': 'hil_gate', 'arguments': {}}})['result']
    assert res['isError']
    assert handle({'jsonrpc': '2.0', 'id': 6, 'method': 'bogus'})['error']['code'] == -32601


def test_http_runner_against_a_fake_farm():
    jobs = {}

    class Farm(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body):
            data = json.dumps(body).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])) or b'{}')
            if self.path == '/jobs':
                if self.headers.get('Authorization') != 'Bearer secret':
                    return self._send(401, {'error': 'unauthorized'})
                if body.get('scenarios') == ['too-many']:
                    return self._send(429, {'error': 'budget_exhausted'})
                jobs['j1'] = body
                return self._send(200, {'job_id': 'j1'})
            return self._send(200, {'cancelled': True})

        def do_GET(self):
            self._send(200, {'status': 'done', 'result': {'build': jobs['j1']['build']}})

    server = HTTPServer(('127.0.0.1', 0), Farm)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f'http://127.0.0.1:{server.server_port}'
        runner = HttpRunner({'url': url, 'token_env': 'FARM'}, env={'FARM': 'secret'})
        assert runner.submit({'build': 'tree-1', 'scenarios': ['b1']}) == 'j1'
        assert runner.status('j1') == {'status': 'done', 'result': {'build': 'tree-1'}}
        assert runner.cancel('j1') is True
        with pytest.raises(HilError) as exc:
            runner.submit({'build': 'tree-1', 'scenarios': ['too-many']})
        assert exc.value.code == 3
        with pytest.raises(HilError) as exc:
            HttpRunner({'url': url}, env={}).submit({'build': 'x'})
        assert exc.value.code == 5
    finally:
        server.shutdown()
    with pytest.raises(HilError) as exc:
        HttpRunner({'url': 'http://127.0.0.1:9'}, env={}).status('j1')
    assert exc.value.code == 5


def test_profile_diff_without_delta_pct_still_finishes_the_job(repo, monkeypatch):
    # A rig runner may report a profile-diff entry without a numeric delta_pct; the job must still finish.
    from backend.hil.runners import MockRunner
    real = MockRunner._result

    def without_delta(self, request):
        result = real(self, request)
        result['profile_diff'] = [{k: v for k, v in d.items() if k != 'delta_pct'} for d in result['profile_diff']]
        result['profile_diff'].append({'task': 'brake_10ms', 'function': 'other', 'delta_pct': '7.5'})
        return result

    monkeypatch.setattr(MockRunner, '_result', without_delta)
    change(repo, 'v.push_back(out);')
    out = core.run(project(repo))
    assert out['status'] == 'fail' and any(f['rule'] == 'PERF-002' for f in out['findings'])
    lines = (repo / '.hil/jobs' / out['job_id'] / 'profile.txt').read_text().splitlines()
    assert lines[0] == 'brake_10ms\tother\t+7.5%' and lines[1].endswith('\tn/a')
