"""examples/external_agent.py must leave a finished session: no open calls, not "running".

On main the example emitted ``llm.before`` with no ``llm.after`` and never emitted
``agent.completed``, so the demo session stayed "running" with a model call in flight.
"""
import importlib
import runpy
import sys

import pytest

from backend.tracer import Tracer


class TracerClient:
    """Stands in for TelemetryClient, writing straight into an in-memory Tracer (no FastAPI needed)."""

    def __init__(self, tracer, fail_on=None):
        self.tracer, self.fail_on, self.session = tracer, fail_on, None

    def connect(self, metadata=None):
        self.session = self.tracer.create(metadata or {})
        self.session.status = 'running'  # as POST /api/external/sessions does
        return self.session.id

    def emit(self, kind, name, payload=None, *, call_id=None, parent_call_id=None):
        if kind == self.fail_on:
            raise OSError('tracer unreachable')
        payload = dict(payload or {})
        if call_id:
            payload['call_id'] = call_id
        return self.tracer.emit(self.session, kind, name, payload)


@pytest.fixture
def example(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_DB', ':memory:')
    monkeypatch.delenv('AGENT_TRACER_INGEST_TOKEN', raising=False)
    # Importing must not connect anywhere (on main it read the token and posted at import time).
    return importlib.reload(importlib.import_module('examples.external_agent'))


def _run(example, **kw):
    client = TracerClient(Tracer(), **kw)
    client.connect()
    example.emit_run(client, pause=0)
    return client.session


def test_example_run_ends_completed(example):
    session = _run(example)
    assert session.status == 'completed'
    assert session.events[-1]['kind'] == 'agent.completed'


def test_example_run_closes_every_call(example):
    session = _run(example)
    assert all(not ids for ids in session.pending_calls.values()), session.pending_calls
    opened = {(e['kind'].split('.')[0], e['call_id']) for e in session.events if e['kind'].endswith('.before')}
    closed = {(e['kind'].split('.')[0], e['call_id']) for e in session.events if e['kind'].endswith(('.after', '.error'))}
    assert ('llm', 'planner-1') in opened
    assert opened == closed


def test_example_marks_run_failed_when_an_emit_fails(example):
    client = TracerClient(Tracer(), fail_on='tool.before')
    client.connect()
    with pytest.raises(OSError):
        example.emit_run(client, pause=0)
    assert client.session.status == 'failed'
    assert client.session.events[-1]['payload']['error_type'] == 'OSError'


def test_main_reads_server_url_from_env(example, monkeypatch, capsys):
    seen = {}

    class Recording(TracerClient):
        def __init__(self, base_url, token):
            super().__init__(Tracer())
            seen.update(url=base_url, token=token, client=self)

    monkeypatch.setattr(example, 'TelemetryClient', Recording)
    monkeypatch.setattr(example.time, 'sleep', lambda s: None)
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    monkeypatch.setenv('AGENT_TRACER_URL', 'http://tracer.test:9000')
    example.main()
    assert seen['url'] == 'http://tracer.test:9000'
    assert seen['client'].session.status == 'completed'
    assert seen['client'].session.id in capsys.readouterr().out

    monkeypatch.delenv('AGENT_TRACER_URL')
    example.main()
    assert seen['url'] == 'http://127.0.0.1:8000'


def test_example_as_script_finishes_its_session(monkeypatch):
    """``python -m examples.external_agent`` end to end, with the client swapped for an in-memory one."""
    import time
    import backend.external_client
    clients = []

    class Recording(TracerClient):
        def __init__(self, base_url, token):
            super().__init__(Tracer())
            clients.append(self)

    monkeypatch.setenv('AGENT_TRACER_DB', ':memory:')
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    monkeypatch.setattr(backend.external_client, 'TelemetryClient', Recording)
    monkeypatch.setattr(time, 'sleep', lambda s: None)
    monkeypatch.delitem(sys.modules, 'examples.external_agent', raising=False)  # runpy warns if it is loaded
    runpy.run_module('examples.external_agent', run_name='__main__')
    (session,) = [c.session for c in clients]
    assert session.status == 'completed'
    assert all(not ids for ids in session.pending_calls.values()), session.pending_calls


def test_example_through_ingest_api(example, monkeypatch):
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    from backend.external_client import TelemetryClient
    from backend.main import app

    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    with TestClient(app) as api:
        def post(self, path, payload):
            response = api.post(path, json=payload, headers={'X-Tracer-Token': self.token})
            assert response.status_code == 200, response.text
            return response.json()

        monkeypatch.setattr(TelemetryClient, '_post', post)
        client = TelemetryClient('http://testserver', 'test-local-token')
        sid = client.connect()
        example.emit_run(client, pause=0)
        session = api.get(f'/api/sessions/{sid}').json()
    assert session['status'] == 'completed'
    llm = [e for e in session['events'] if e['kind'].startswith('llm.')]
    assert [e['kind'] for e in llm] == ['llm.before', 'llm.after']
    assert llm[0]['call_id'] == llm[1]['call_id']


@pytest.mark.parametrize("interrupt", [False, True])
def test_example_via_http_request_boundary(example, monkeypatch, interrupt):
    """Exercise real request encoding and ingest routes without opening a socket."""
    import io
    import json
    import urllib.error
    import urllib.request
    from fastapi.testclient import TestClient
    from backend.external_client import TelemetryClient
    from backend.main import app

    token = 'test-local-token'
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', token)
    received = []
    with TestClient(app) as api:
        def urlopen(request, timeout):
            assert request.full_url.startswith('http://mock-collector.test/')
            assert request.get_method() == 'POST'
            assert request.get_header('X-tracer-token') == token
            payload = json.loads(request.data)
            if interrupt and payload.get('kind') == 'llm.after':
                raise urllib.error.URLError('synthetic interruption')
            path = request.full_url.removeprefix('http://mock-collector.test')
            response = api.post(path, json=payload, headers=dict(request.header_items()))
            assert response.status_code == 200, response.text
            received.append(payload)
            return io.BytesIO(response.content)

        monkeypatch.setattr(urllib.request, 'urlopen', urlopen)
        client = TelemetryClient('http://mock-collector.test', token)
        sid = client.connect()
        if interrupt:
            with pytest.raises(urllib.error.URLError):
                example.emit_run(client, pause=0)
        else:
            example.emit_run(client, pause=0)
        session = api.get(f'/api/sessions/{sid}').json()
        events = session['events']
        starts = {(e['kind'].split('.')[0], e['call_id']) for e in events
                  if e['kind'].endswith('.before')}
        ends = {(e['kind'].split('.')[0], e['call_id']) for e in events
                if e['kind'].endswith(('.after', '.error'))}
        if interrupt:
            assert session['status'] == 'failed'
            assert events[-1]['kind'] == 'agent.failed'
            assert starts - ends == {('llm', 'planner-1')}
            assert not any(e['kind'] == 'agent.completed' for e in events)
        else:
            assert session['status'] == 'completed'
            assert starts == ends == {('llm', 'planner-1'), ('tool', 'pytest-1')}
            assert events[-1]['kind'] == 'agent.completed'
        assert events[0]['kind'] == 'agent.connected'
        assert [e['kind'] for e in received if 'kind' in e] == [e['kind'] for e in events[1:]]
