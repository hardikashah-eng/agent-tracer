"""The HIL calibration ledger must survive a write that dies part-way (full disk, kill, crash).

``Path.write_text`` truncates the ledger before it writes, so an interrupted write used to leave an
empty or cut-off file that every later ``hil check``, ``run`` and ``suggest`` failed to parse.
"""
import errno
import json
import pathlib

import pytest

from backend.hil import core
from backend.hil.config import load_project
from tests.test_hil import change, repo  # noqa: F401  (fixture)


def _fail_ledger_writes(monkeypatch):
    """Make any write to the ledger (or a file beside it named after it) stop half-way with ENOSPC."""
    real = pathlib.Path.write_text

    def write_text(self, data, *args, **kwargs):
        if self.name.startswith('calibration.json'):
            real(self, data[: len(data) // 2], *args, **kwargs)
            raise OSError(errno.ENOSPC, 'No space left on device')
        return real(self, data, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, 'write_text', write_text)


def _ledger(repo):
    return repo / '.hil/calibration.json'


def _first_failing_run(repo):
    change(repo, 'v.push_back(out);')
    project = load_project(repo)
    assert core.run(project)['status'] == 'fail'
    before = _ledger(repo).read_text()
    json.loads(before)
    return project, before


def test_interrupted_write_after_a_result_keeps_the_old_ledger(repo, monkeypatch):
    project, before = _first_failing_run(repo)
    p = repo / 'src/brake/torque.c'
    p.write_text(p.read_text().replace('v.push_back(out);', 'std::lock_guard<std::mutex> g(m);'))
    _fail_ledger_writes(monkeypatch)
    with pytest.raises(OSError):
        core.run(project)
    assert _ledger(repo).read_text() == before
    assert sorted(x.name for x in _ledger(repo).parent.glob('calibration.json*')) == ['calibration.json']
    monkeypatch.undo()
    assert core.check(project)['impact']  # the next command can still read the ledger


def test_interrupted_write_in_suggest_applied_keeps_the_old_ledger(repo, monkeypatch):
    project, before = _first_failing_run(repo)
    _fail_ledger_writes(monkeypatch)
    with pytest.raises(OSError):
        core.suggest(project, applied='spsc_queue')
    assert _ledger(repo).read_text() == before
    assert sorted(x.name for x in _ledger(repo).parent.glob('calibration.json*')) == ['calibration.json']


def test_ledger_writes_still_land(repo):
    project, _ = _first_failing_run(repo)
    core.suggest(project, applied='spsc_queue')
    cal = json.loads(_ledger(repo).read_text())
    assert cal['remedies']['spsc_queue']['applied'] == 1
    assert not (repo / '.hil/calibration.json.tmp').exists()
