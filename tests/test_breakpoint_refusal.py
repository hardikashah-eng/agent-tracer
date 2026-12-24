"""Breakpoints are refused (409) on sessions that can never stop at one.

The first group runs without FastAPI; the API group skips where FastAPI is not installed.
"""
import os

import pytest

os.environ.setdefault('AGENT_TRACER_DB', ':memory:')

from backend.breakpoints import (FINISHED_MESSAGE, RESTORED_MESSAGE, TELEMETRY_ONLY_MESSAGE,  # noqa: E402
                                 breakpoint_refusal)
from backend.tracer import TERMINAL, Tracer  # noqa: E402


def external_session(t):
    """The shape create_external gives a session: running, first event agent.connected/telemetry-only."""
    s = t.create()
    s.status = 'running'
    t.emit(s, 'agent.connected', 'external-harness', {'mode': 'telemetry-only'})
    return s


@pytest.mark.parametrize('status', ['created', 'running', 'paused'])
def test_live_in_process_session_accepts_breakpoints(status):
    t = Tracer()
    s = t.create()
    s.status = status
    t.emit(s, 'agent.start', 'example-agent', {'task': 'x'})
    assert breakpoint_refusal(s) is None


def test_external_session_is_refused():
    s = external_session(Tracer())
    assert breakpoint_refusal(s) == TELEMETRY_ONLY_MESSAGE


def test_external_session_still_refused_after_more_events_and_completion():
    t = Tracer()
    s = external_session(t)
    t.emit(s, 'tool.before', 'search', {})
    t.emit(s, 'agent.completed', 'external-harness', {})
    assert s.status == 'completed'
    assert breakpoint_refusal(s) == TELEMETRY_ONLY_MESSAGE


def test_external_breakpoint_really_never_fires():
    """Why the refusal is right: ingested events go through emit, which never pauses."""
    t = Tracer()
    s = external_session(t)
    s.breakpoints.append({'kind': 'tool.before', 'name': '*', 'enabled': True})
    t.emit(s, 'tool.before', 'search', {})
    assert not s.paused and s.status == 'running'
    assert [e['kind'] for e in s.events] == ['agent.connected', 'tool.before']


@pytest.mark.parametrize('status', sorted(TERMINAL))
def test_finished_session_is_refused(status):
    s = Tracer().create()
    s.status = status
    assert breakpoint_refusal(s) == FINISHED_MESSAGE


def test_restored_trace_is_refused_even_if_status_looks_live():
    s = Tracer().create()
    s.restored = True
    s.status = 'running'
    assert breakpoint_refusal(s) == RESTORED_MESSAGE


def test_other_first_events_are_not_telemetry_only():
    t = Tracer()
    s = t.create()
    s.status = 'running'
    t.emit(s, 'agent.connected', 'harness', {'mode': 'cooperative'})
    assert breakpoint_refusal(s) is None
    s.events = ['not-a-dict']
    assert breakpoint_refusal(s) is None
    s.events = [{'kind': 'agent.connected', 'payload': 'telemetry-only'}]
    assert breakpoint_refusal(s) is None


@pytest.fixture
def api(monkeypatch):
    pytest.importorskip('fastapi')
    pytest.importorskip('httpx')
    from fastapi.testclient import TestClient
    from backend.main import app
    from backend.tracer import tracer
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    with TestClient(app) as client:
        yield client, tracer


def test_api_refuses_breakpoint_on_external_session(api):
    client, _ = api
    sid = client.post('/api/external/sessions', headers={'X-Tracer-Token': 'test-local-token'}).json()['id']
    response = client.post(f'/api/sessions/{sid}/breakpoints', json={'kind': 'tool.before', 'name': '*'})
    assert response.status_code == 409
    assert 'telemetry-only' in response.json()['detail']
    assert client.get(f'/api/sessions/{sid}').json()['breakpoints'] == []


def test_api_refuses_breakpoint_on_finished_and_restored_sessions(api):
    client, tracer = api
    finished = tracer.create()
    finished.status = 'completed'
    restored = tracer.create()
    restored.restored = True
    restored.status = 'interrupted'
    for s, detail in ((finished, FINISHED_MESSAGE), (restored, RESTORED_MESSAGE)):
        response = client.post(f'/api/sessions/{s.id}/breakpoints', json={'kind': '*'})
        assert response.status_code == 409
        assert response.json()['detail'] == detail
        assert s.breakpoints == []


def test_api_still_accepts_breakpoints_on_live_session_and_removal_on_restored(api):
    client, tracer = api
    live = tracer.create()
    response = client.post(f'/api/sessions/{live.id}/breakpoints', json={'kind': 'tool.before', 'name': 'run_*'})
    assert response.status_code == 200
    assert response.json()['breakpoints'][0]['name'] == 'run_*'
    restored = tracer.create()
    restored.breakpoints.append({'kind': '*', 'name': '*', 'enabled': True})
    restored.restored = True
    response = client.delete(f'/api/sessions/{restored.id}/breakpoints/0')
    assert response.status_code == 200
    assert response.json()['breakpoints'] == []
