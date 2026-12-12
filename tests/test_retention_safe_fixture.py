import json
import subprocess
import sys

from fastapi.testclient import TestClient

from backend.main import app, tracer
from backend.storage import SQLiteStore
from backend.tracer import Tracer


def test_expired_terminal_sessions_disappear_from_disk_and_api(monkeypatch, tmp_path):
    store = SQLiteStore(tmp_path / 'sessions.sqlite')
    t = Tracer(store, retention_seconds=100)
    monkeypatch.setattr('backend.main.tracer', t)
    running = t.create()
    running.status, running.recorded_at = 'running', 1
    t.persist(running)
    terminal = t.create()
    terminal.status, terminal.recorded_at = 'completed', 1
    t.persist(terminal)
    c = TestClient(app)
    assert c.get('/api/sessions/' + terminal.id).status_code == 404
    assert [s['id'] for s in c.get('/api/sessions').json()] == [running.id]
    assert [s['id'] for s in store.load()] == [running.id]
    store.close()


def test_retention_prunes_after_restart(tmp_path):
    store = SQLiteStore(tmp_path / 'sessions.sqlite')
    original = Tracer(store)
    terminal = original.create()
    terminal.status, terminal.recorded_at = 'completed', 1
    original.persist(terminal)
    assert not Tracer(store, retention_seconds=100).sessions
    assert not store.load()
    store.close()


def test_download_is_allowlisted_and_runs_in_ci(tmp_path):
    s = tracer.create({'private': 'seeded-secret-tenant'})
    cid = 'seeded-secret-call-id'
    tracer.emit(s, 'tool.before', 'seeded-secret-tool-name',
                {'call_id': cid, 'arguments': {'credentials': 'seeded-secret-argument'}})
    tracer.emit(s, 'tool.after', 'seeded-secret-tool-name',
                {'call_id': cid, 'result': {'passed': True, 'token': 'seeded-secret-result'}})
    c = TestClient(app)
    url = f'/api/sessions/{s.id}/regression'
    data = {'assertions': [{'call_id': cid, 'path': ['result', 'passed'], 'equals': True}]}
    result = c.post(url, json=data)
    assert result.status_code == 200, result.text
    assert 'seeded-secret' not in result.text
    assert result.headers['cache-control'] == 'no-store'
    fixture = result.json()
    assert fixture['mode'] == 'safe-ci-contracts'
    assert fixture['calls'][0]['response'] == {'result': {'passed': True}}
    dest = tmp_path / 'fixture.json'
    dest.write_text(json.dumps(fixture))
    actual = subprocess.run([sys.executable, '-m', 'backend.replay', str(dest)], capture_output=True)
    assert actual.returncode == 0, actual.stderr
    assert json.loads(actual.stdout)['external_calls'] == 0
    data['assertions'][0]['path'] = ['result', 'token']
    data['assertions'][0]['equals'] = 'seeded-secret-result'
    rejected = c.post(url, json=data)
    assert rejected.status_code == 422
    assert 'seeded-secret' not in rejected.text
    tracer.sessions.pop(s.id)
