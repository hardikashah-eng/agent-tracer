"""A corrupt calibration ledger is an input error (exit 2), never a crash that fails the HIL gate open."""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.__main__ import main as cli
from backend.hil.config import HilError, load_project
from backend.hil.hook import run as hook
from backend.hil.mcp_server import handle

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
PUSH = {'tool_name': 'Bash', 'tool_input': {'command': 'git push origin HEAD'}}


def _git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    cfg = {'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
           'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0.05,
           'runner': {'type': 'mock', 'polls_until_done': 1, 'infra_failures': 0}}
    (tmp_path / '.hil.json').write_text(json.dumps(cfg))
    _git(tmp_path, 'init', '-q', '-b', 'main')
    _git(tmp_path, 'config', 'user.email', 't@t')
    _git(tmp_path, 'config', 'user.name', 't')
    _git(tmp_path, 'add', '-A')
    _git(tmp_path, 'commit', '-qm', 'init')
    torque = tmp_path / 'src/brake/torque.c'
    torque.write_text(BASE.replace('    float out = requested;\n', '    float out = requested;\n    v.push_back(out);\n'))
    (tmp_path / '.hil').mkdir()
    return tmp_path


def _ledger(repo, text):
    (repo / '.hil/calibration.json').write_text(text)


@pytest.mark.parametrize('text', ['{"patterns": {', '["not", "an", "object"]'])
def test_inputs_raise_hil_error_for_bad_ledger(repo, text):
    _ledger(repo, text)
    with pytest.raises(HilError) as exc:
        core.check(load_project(repo))
    assert exc.value.code == 2 and 'calibration' in str(exc.value).lower()


def test_cli_gate_exits_2_not_1(repo, capsys):
    _ledger(repo, '{"patterns": {')
    assert cli(['--cwd', str(repo), 'gate']) == 2
    assert 'Cannot read calibration ledger' in capsys.readouterr().err


def test_cli_gate_json_reports_error(repo, capsys):
    _ledger(repo, '{"patterns": {')
    assert cli(['--json', '--cwd', str(repo), 'gate']) == 2
    out = json.loads(capsys.readouterr().out)
    assert out['status'] == 'error' and out['code'] == 2


def test_pretool_hook_blocks_push(repo):
    _ledger(repo, '{"patterns": {')
    code, message = hook('pretool', {'cwd': str(repo), **PUSH})
    assert code == 2 and 'push blocked' in message


def test_stop_hook_reports_instead_of_crashing(repo):
    _ledger(repo, '{"patterns": {')
    code, message = hook('stop', {'cwd': str(repo)})
    assert code == 0 and 'could not run' in message


def test_mcp_gate_answers_the_request(repo, monkeypatch):
    _ledger(repo, '{"patterns": {')
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(repo))
    reply = handle({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call', 'params': {'name': 'hil_gate', 'arguments': {}}})
    assert reply['id'] == 7 and reply['result']['isError'] is True
    assert 'calibration' in reply['result']['content'][0]['text'].lower()


def test_valid_ledger_still_used(repo):
    _ledger(repo, json.dumps({'patterns': {}, 'surprises': 0}))
    info = core.check(load_project(repo))
    assert info['plan']['hil_required'] is True
