"""A HIL job that is still running is a normal MCP outcome, not a tool error.

``hil_status`` with a job id polls once and ``hil_wait`` returns when its timeout ends; both report a job the
rig has not finished as status ``pending`` (exit code 5). HIL_AGENT_LOOP.md lists that as "still running" and the
summary tells the agent to wait again later, so the MCP result must not set ``isError``: an agent that sees a
tool error may abandon or resubmit a job that is simply still on the rig.
"""
import json
import subprocess

import pytest

from backend.hil.mcp_server import TOOLS, handle

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}


def _git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def slow_rig(tmp_path, monkeypatch):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    runner = {'type': 'mock', 'polls_until_done': 1000, 'infra_failures': 0,
              'tasks': {'brake_10ms': {'latency_p99_ms': {'baseline': 7.0, 'sd': 0.03}}}, 'effects': {'heap_alloc': 0.05}}
    (tmp_path / '.hil.json').write_text(json.dumps({
        'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'calibration': '.hil/calibration.json',
        'base_ref': 'main', 'poll_seconds': 0, 'timeout_minutes': 0, 'runner': runner}))
    _git(tmp_path, 'init', '-q', '-b', 'main')
    _git(tmp_path, 'config', 'user.email', 't@t')
    _git(tmp_path, 'config', 'user.name', 't')
    _git(tmp_path, 'add', '-A')
    _git(tmp_path, 'commit', '-qm', 'init')
    p = tmp_path / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('    float out = requested;\n', '    float out = requested;\n    v.push_back(out);\n'))
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(tmp_path))
    return tmp_path


def _call(name, arguments, mid=1):
    res = handle({'jsonrpc': '2.0', 'id': mid, 'method': 'tools/call', 'params': {'name': name, 'arguments': arguments}})
    result = res['result']
    text = result['content'][0]['text']
    return result, json.loads(text.split('\n\n', 1)[1])


def test_hil_wait_timeout_on_running_job_is_not_a_tool_error(slow_rig):
    result, out = _call('hil_run', {})
    assert not result['isError'] and out['status'] == 'submitted'
    result, out = _call('hil_wait', {'job': out['job_id'], 'timeout_minutes': 0}, mid=2)
    assert out['status'] == 'pending' and out['code'] == 5  # the CLI exit code stays as documented
    assert 'still' in result['content'][0]['text']
    assert result['isError'] is False


def test_hil_status_poll_of_running_job_is_not_a_tool_error(slow_rig):
    _, sub = _call('hil_run', {})
    result, out = _call('hil_status', {'job': sub['job_id']}, mid=2)
    assert out['status'] == 'pending' and out['job_status'] in ('submitted', 'queued', 'running')
    assert result['isError'] is False


def test_other_exit_code_5_outcomes_stay_tool_errors(slow_rig):
    _, sub = _call('hil_run', {})
    result, out = _call('hil_cancel', {'job': sub['job_id']}, mid=2)
    assert out['status'] == 'cancelled' and not result['isError']
    result, out = _call('hil_wait', {'job': sub['job_id']}, mid=3)
    assert out['status'] == 'cancelled' and out['code'] == 5
    assert result['isError'] is True


def test_hil_wait_description_says_pending_is_not_an_error():
    desc = next(t['description'] for t in TOOLS if t['name'] == 'hil_wait')
    assert 'pending' in desc and 'not an error' in desc
