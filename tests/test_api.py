from fastapi.testclient import TestClient
from backend.main import app


def test_external_ingestion_and_websocket(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    headers = {'X-Tracer-Token': 'test-local-token'}
    with TestClient(app) as client:
        assert client.post('/api/external/sessions').status_code == 401
        sid = client.post('/api/external/sessions', headers=headers).json()['id']
        with client.websocket_connect(f'/ws/sessions/{sid}') as ws:
            assert ws.receive_json()['type'] == 'snapshot'
            response = client.post(f'/api/external/sessions/{sid}/events', headers=headers,
                                   json={'kind': 'tool.after', 'name': 'example', 'payload': {'result': 42}})
            assert response.status_code == 200
            assert ws.receive_json()['data']['payload']['result'] == 42
        assert client.get(f'/api/sessions/{sid}').json()['events'][-1]['name'] == 'example'


def test_compiled_frontend_routes():
    from backend.main import DIST
    import pytest
    if DIST is None:
        pytest.skip('Run npm run build first to verify compiled UI')
    with TestClient(app) as client:
        for page in ('/', '/sidecar.html'):
            assert client.get(page).status_code == 200
        for asset in (DIST / 'assets').iterdir():
            assert client.get('/assets/' + asset.name).status_code == 200


def test_external_ingestion_cannot_write_cooperative_or_imported_sessions(monkeypatch):
    from backend.tracer import tracer

    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-local-token')
    headers = {'X-Tracer-Token': 'test-local-token'}
    # User-provided metadata cannot grant ingest authority.
    cooperative = tracer.create({'external_ingest': True, 'mode': 'telemetry-only'})
    tracer.emit(cooperative, 'agent.start', 'demo')
    imported, = tracer.import_timelines([[]])
    event = {'kind': 'tool.after', 'name': 'example', 'payload': {'result': 42}}
    with TestClient(app) as client:
        for session in (cooperative, imported):
            old_seq, old_events = session.seq, list(session.events)
            response = client.post(f'/api/external/sessions/{session.id}/events', headers=headers, json=event)
            assert response.status_code == 409
            assert session.seq == old_seq and session.events == old_events
        sid = client.post('/api/external/sessions', headers=headers).json()['id']
        live = tracer.get(sid)
        assert client.post(f'/api/external/sessions/{sid}/events', headers=headers, json=event).status_code == 200
        assert live.seq == 2
