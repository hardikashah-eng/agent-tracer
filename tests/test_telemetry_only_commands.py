"""Debugger commands on telemetry-only external sessions answer 409 instead of a silent 200.

The first tests need no FastAPI: they drive ``backend.controls`` with sessions built the way
``POST /api/external/sessions`` builds them, and read the route's source. The last one runs the
HTTP route and needs FastAPI (CI).
"""
import ast
from pathlib import Path

import pytest

from backend.tracer import Tracer

MAIN = Path(__file__).resolve().parents[1] / 'backend' / 'main.py'


def external_session(t):
    # Mirrors create_external in backend/main.py.
    s = t.create({})
    s.status = 'running'
    t.emit(s, 'agent.connected', 'external-harness', {'mode': 'telemetry-only'})
    return s


def test_external_sessions_are_telemetry_only_and_refuse_every_control():
    from backend.controls import command_refusal, is_telemetry_only
    t = Tracer()
    s = external_session(t)
    t.emit(s, 'tool.before', 'search', {'query': 'x'})
    assert is_telemetry_only(s)
    for action in ('pause', 'resume', 'step', 'cancel'):
        message = command_refusal(s, action)
        assert message and 'telemetry-only' in message, action
    # Unknown actions keep their 400 from the route.
    assert command_refusal(s, 'rewind') is None


def test_in_process_sessions_still_accept_controls():
    from backend.controls import command_refusal, is_telemetry_only
    t = Tracer()
    empty = t.create({})
    assert not is_telemetry_only(empty)
    run = t.create({})
    t.emit(run, 'agent.start', 'sample', {'task': 'x'})
    # A later agent.connected (an agent reporting a reconnect, say) does not make a run telemetry-only.
    t.emit(run, 'agent.connected', 'external-harness', {'mode': 'telemetry-only'})
    other_mode = t.create({})
    t.emit(other_mode, 'agent.connected', 'harness', {'mode': 'cooperative'})
    odd_payload = t.create({})
    odd_payload.events.append({'seq': 1, 'kind': 'agent.connected', 'name': 'x', 'payload': None})
    for s in (empty, run, other_mode, odd_payload):
        assert not is_telemetry_only(s)
        for action in ('pause', 'resume', 'step', 'cancel'):
            assert command_refusal(s, action) is None


def test_pause_on_external_session_never_fires_so_refusing_it_is_honest():
    # Why the route must refuse: on main, pause adds a temporary breakpoint, but ingest uses
    # emit (no checkpoint), so the session never pauses and the breakpoint just sits there.
    t = Tracer()
    s = external_session(t)
    t.command(s, 'pause')
    t.emit(s, 'tool.before', 'search', {})
    assert not s.paused and s.status == 'running'
    assert [e['kind'] for e in s.events] == ['agent.connected', 'tool.before']


def test_command_route_checks_refusal_before_acting():
    tree = ast.parse(MAIN.read_text())
    route = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'command')
    source = ast.get_source_segment(MAIN.read_text(), route)
    assert 'command_refusal(' in source, 'command route does not refuse telemetry-only sessions'
    assert source.index('command_refusal(') < source.index('tracer.command(')
    assert source.index('command_refusal(') < source.index('.cancel()')


def test_create_external_still_marks_sessions_telemetry_only():
    # Detection reads the first event; keep it in step with what create_external emits.
    from backend.controls import TELEMETRY_ONLY
    tree = ast.parse(MAIN.read_text())
    route = next(n for n in tree.body if isinstance(n, ast.AsyncFunctionDef) and n.name == 'create_external')
    source = ast.get_source_segment(MAIN.read_text(), route)
    assert f"'agent.connected', 'external-harness', {{'mode': '{TELEMETRY_ONLY}'}}" in source
    assert source.count("tracer.emit(") == 1


def test_command_route_answers_409_for_external_sessions(monkeypatch):
    pytest.importorskip('fastapi')
    pytest.importorskip('httpx')
    from fastapi.testclient import TestClient
    from backend.main import app
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    headers = {'X-Tracer-Token': 'test-local-token'}
    with TestClient(app) as client:
        sid = client.post('/api/external/sessions', headers=headers).json()['id']
        for action in ('pause', 'step', 'resume', 'cancel'):
            response = client.post(f'/api/sessions/{sid}/command', json={'action': action})
            assert response.status_code == 409, action
            assert 'telemetry-only' in response.json()['detail']
        assert client.post(f'/api/sessions/{sid}/command', json={'action': 'rewind'}).status_code == 400
        snap = client.get(f'/api/sessions/{sid}').json()
        assert snap['breakpoints'] == [] and snap['paused'] is False and snap['status'] == 'running'
        # Ingest keeps working after a refused command.
        ok = client.post(f'/api/external/sessions/{sid}/events', headers=headers,
                         json={'kind': 'tool.after', 'name': 'example', 'payload': {}})
        assert ok.status_code == 200
