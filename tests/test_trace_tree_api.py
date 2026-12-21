"""HTTP routes for the cross-agent trace tree (needs FastAPI)."""
import copy
import json
from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import app
from backend.tracer import tracer

EXAMPLE = Path(__file__).resolve().parents[1] / 'examples' / 'trace_tree' / 'three_agents.json'


def test_trace_routes_return_the_stitched_tree():
    sessions = copy.deepcopy(json.loads(EXAMPLE.read_text(encoding='utf-8')))
    tracer.import_recorded(sessions)
    root_id, child_id, grandchild_id = (s['id'] for s in sessions)
    with TestClient(app) as client:
        listed = client.get('/api/traces').json()
        [summary] = [t for t in listed if root_id in t['sessions']]
        assert summary['trace_id'] == root_id and summary['handoffs'] == 2 and 'roots' not in summary
        trace = client.get(f'/api/traces/{root_id.upper()}').json()
        assert trace['sessions'] == [root_id, child_id, grandchild_id]
        assert trace['roots'][0]['agent'] == 'orchestrator'
        assert client.get(f'/api/sessions/{grandchild_id}/trace').json()['trace_id'] == root_id
        assert client.get('/api/traces/' + '0' * 31 + '1').status_code == 404
        assert client.get('/api/sessions/no-such-session/trace').status_code == 404
        solo = tracer.create({'agent': 'solo'})
        assert all(solo.id not in t['sessions'] for t in client.get('/api/traces').json())
        assert any(solo.id in t['sessions'] for t in client.get('/api/traces?all=true').json())
