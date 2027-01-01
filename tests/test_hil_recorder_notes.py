"""HIL recorder notes: one note per failure cause, naming the env var to fix on an HTTP refusal."""
import io
import json
import urllib.error
import urllib.request
from types import SimpleNamespace

from backend.hil import core
from tests.test_hil import change, project, repo, write_config  # noqa: F401 - repo is a fixture

ENV = {'AGENT_TRACER_INGEST_TOKEN': 'tok', 'AGENT_TRACER_SESSION': 'sess1'}


class _State:
    def __init__(self):
        self.logged = []

    def log_event(self, kind, name, payload):
        self.logged.append(kind)


def _recorder(cfg=None, env=ENV):
    from backend.hil.recorder import Recorder
    proj = SimpleNamespace(config={'tracer': {'url': 'http://tracer.local', **(cfg or {})}})
    return Recorder(proj, _State(), env=env)


def _http_error(code, reason):
    return urllib.error.HTTPError('http://tracer.local/x', code, reason, {}, io.BytesIO(b'{"detail": "x"}'))


def test_outage_gives_one_note_for_all_lost_events(monkeypatch):
    def down(req, timeout=0):
        raise urllib.error.URLError(ConnectionRefusedError(111, 'Connection refused'))

    monkeypatch.setattr(urllib.request, 'urlopen', down)
    rec = _recorder()
    for kind in ('hil.plan', 'build.completed', 'hil.result'):
        rec.emit(kind, 'hil-loop', {})
    assert rec.state.logged == ['hil.plan', 'build.completed', 'hil.result']
    assert len(rec.warnings) == 1
    note = rec.warnings[0]
    assert 'hil.plan, build.completed, hil.result' in note and 'Connection refused' in note
    assert 'events kept in .hil/events.jsonl' in note


def test_rejected_token_note_names_the_token_env_var_not_its_value(monkeypatch):
    def refuse(req, timeout=0):
        raise _http_error(401, 'Unauthorized')

    monkeypatch.setattr(urllib.request, 'urlopen', refuse)
    rec = _recorder({'token_env': 'MY_TRACER_TOKEN'}, env={'MY_TRACER_TOKEN': 'sekrit-value', 'AGENT_TRACER_SESSION': 's'})
    rec.emit('hil.result', 'hil-loop', {})
    [note] = rec.warnings
    assert 'HTTP 401' in note and 'MY_TRACER_TOKEN' in note and 'sekrit-value' not in note


def test_unknown_session_note_names_the_session_env_var(monkeypatch):
    def missing(req, timeout=0):
        raise _http_error(404, 'Not Found')

    monkeypatch.setattr(urllib.request, 'urlopen', missing)
    rec = _recorder()
    rec.emit('hil.plan', 'hil-loop', {})
    [note] = rec.warnings
    assert 'HTTP 404' in note and 'AGENT_TRACER_SESSION' in note and "'sess1'" in note


def test_background_run_with_tracer_down_has_a_single_note(repo, monkeypatch):  # noqa: F811
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    write_config(repo, calibration=None, tracer={'url': 'http://tracer.local'})
    sent = []

    def down(req, timeout=0):
        sent.append(json.loads(req.data)['kind'])
        raise OSError('connection refused')

    monkeypatch.setattr(urllib.request, 'urlopen', down)
    change(repo, 'std::lock_guard<std::mutex> g(m);')
    out = core.run(project(repo), background=True)
    assert out['status'] == 'submitted' and sent == ['hil.plan', 'build.completed']
    recording = [n for n in out['notes'] if 'recording failed' in n]
    assert recording == ['agent-tracer recording failed for hil.plan, build.completed (connection refused); '
                         'events kept in .hil/events.jsonl']
    assert out['summary'].count('recording failed') == 1
