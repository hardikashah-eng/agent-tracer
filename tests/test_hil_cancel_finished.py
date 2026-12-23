"""Cancelling a HIL job that already finished must keep its result.

On main, ``hil cancel`` on a finished job asked the farm to cancel it and then overwrote the
local status with ``cancelled``: a passed build lost its pass, ``hil gate`` blocked the change,
and the next ``hil run`` resubmitted the same build and spent another job from the rig budget.
"""
import json

import pytest

from backend.hil import core
from backend.hil.__main__ import main as cli
from backend.hil.config import HilError
from backend.hil.mcp_server import handle
from tests.test_hil import change, project, repo, write_config  # noqa: F401 - repo is a fixture


def _passed_job(root):
    write_config(root, calibration=None)  # keep the plan stable between runs
    change(root, 'std::lock_guard<std::mutex> g(m);')
    out = core.run(project(root))
    assert out['status'] == 'pass' and core.gate(project(root))['satisfied']
    return out['job_id']


def _state(root):
    return json.loads((root / '.hil/state.json').read_text())


def test_cancel_after_pass_keeps_the_pass(repo):  # noqa: F811
    job_id = _passed_job(repo)
    out = core.cancel(project(repo), job_id)
    assert out['status'] == 'already_finished' and out['code'] == 0
    assert out['job_status'] == 'done' and out['verdict'] == 'pass'
    assert 'nothing to cancel' in out['summary']
    job = _state(repo)['jobs'][job_id]
    assert job['status'] == 'done' and job['verdict'] == 'pass'
    assert core.gate(project(repo))['satisfied']


def test_cancel_after_pass_does_not_spend_another_rig_job(repo):  # noqa: F811
    job_id = _passed_job(repo)
    core.cancel(project(repo), job_id)
    again = core.run(project(repo))
    assert again['status'] == 'pass' and again['reused'] and again['job_id'] == job_id
    assert _state(repo)['jobs_used'] == 1


def test_cancel_after_fail_keeps_the_verdict(repo):  # noqa: F811
    write_config(repo, calibration=None)
    change(repo, 'v.push_back(out);')
    job_id = core.run(project(repo))['job_id']
    out = core.cancel(project(repo), job_id)
    assert out['status'] == 'already_finished' and out['verdict'] == 'fail'
    gate = core.gate(project(repo))
    assert not gate['satisfied'] and 'HIL failed' in gate['reason']


def test_cancel_finished_job_does_not_call_the_farm(repo, monkeypatch):  # noqa: F811
    job_id = _passed_job(repo)

    def boom(_project):
        raise AssertionError('the farm must not be asked to cancel a finished job')

    monkeypatch.setattr(core, 'make_runner', boom)
    assert core.cancel(project(repo), job_id)['status'] == 'already_finished'


def test_cli_and_mcp_cancel_of_finished_job(repo, capsys, monkeypatch):  # noqa: F811
    job_id = _passed_job(repo)
    assert cli(['--cwd', str(repo), 'cancel', job_id]) == 0
    assert 'already finished (done, pass)' in capsys.readouterr().out
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(repo))
    reply = handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                    'params': {'name': 'hil_cancel', 'arguments': {'job': job_id}}})
    assert reply['result']['isError'] is False
    assert 'nothing to cancel' in reply['result']['content'][0]['text']
    assert core.gate(project(repo))['satisfied']


def test_pending_job_still_cancels(repo):  # noqa: F811
    write_config(repo, calibration=None, runner={'polls_until_done': 5})
    change(repo, 'std::lock_guard<std::mutex> g(m);')
    job = core.run(project(repo), background=True)
    out = core.cancel(project(repo), job['job_id'])
    assert out['status'] == 'cancelled' and out['code'] == 0
    assert _state(repo)['jobs'][job['job_id']]['status'] == 'cancelled'
    with pytest.raises(HilError):
        core.cancel(project(repo), 'no-such-job')
