from fastapi.testclient import TestClient

from backend.main import app
from backend.tracer import tracer


def _session(*attempts):
    s = tracer.create({'purpose': 'outcome-cost-test'})
    for i, (result, cost) in enumerate(attempts):
        name = 'model'
        cid = f'attempt-{i}'
        tracer.emit(s, 'llm.before', name, {'call_id': cid})
        tracer.emit(s, f'llm.{result}', name, {'cost_usd': cost, 'call_id': cid})
    return s.id


def test_cost_and_correction_history_round_trip():
    accepted = _session(('error', 0.10), ('after', 0.20))
    failed = _session(('error', 0.15))
    unreviewed = _session(('after', 0.05))
    endpoint = f'/api/sessions/{accepted}/outcomes'
    params = [('session_id', sid) for sid in (accepted, failed, unreviewed, accepted)]
    with TestClient(app) as client:
        r = client.post(endpoint, json={'verdict': 'accepted', 'rubric_version': 'v1'})
        assert r.status_code == 201
        prior = r.json()
        assert client.post(f'/api/sessions/{failed}/outcomes',
                           json={'verdict': 'failed', 'rubric_version': 'v1'}).status_code == 201
        assert client.post(endpoint, json={'verdict': 'maybe', 'rubric_version': 'v1'}).status_code == 422
        assert client.post(endpoint, json={'verdict': 'failed', 'rubric_version': ' '}).status_code == 422
        assert client.post(f'/api/sessions/{accepted}/labels',
                           json={'name': 'reviewed_outcome', 'value': 'accepted'}).status_code == 422
        assert client.delete(f"/api/sessions/{accepted}/labels/{prior['id']}").status_code == 409
        r = client.get('/api/outcomes/cost', params=params)
        assert r.status_code == 200
        report = r.json()
        assert report['outcomes'] == {'accepted': 1, 'failed': 1, 'unreviewed': 1}
        assert report['observed_cost_usd'] == 0.50 and report['reported_cost_usd'] == 0.50
        assert report['calls_by_cost_source'] == {'reported': 4, 'inferred': 0, 'unpriced': 0}
        assert report['cost_per_accepted_usd'] is None and report['withheld_reasons'] == ['unreviewed_sessions']
        reviewed = client.get('/api/outcomes/cost', params=params[:2]).json()
        assert reviewed['cost_per_accepted_usd'] == 0.45
        correction = client.post(endpoint, json={'verdict': 'failed', 'rubric_version': 'v2'}).json()
        history = client.get(endpoint).json()
        assert history == {'current': correction, 'history': [prior, correction]}
        updated = client.get('/api/outcomes/cost', params=params).json()
        assert updated['outcomes'] == {'accepted': 0, 'failed': 2, 'unreviewed': 1}
        assert updated['rubric_versions'] == ['v1', 'v2']
        assert updated['observed_cost_usd'] == 0.50
        assert set(updated['withheld_reasons']) == {'unreviewed_sessions', 'mixed_rubric_versions', 'no_accepted_sessions'}


def test_missing_usage_is_not_free():
    sid = _session(('error', None), ('after', 0))
    with TestClient(app) as client:
        assert client.post(f'/api/sessions/{sid}/outcomes',
                           json={'verdict': 'accepted', 'rubric_version': 'r1'}).status_code == 201
        report = client.get('/api/outcomes/cost', params={'session_id': sid}).json()
    assert report['observed_cost_usd'] == 0
    assert report['calls_by_cost_source'] == {'reported': 1, 'inferred': 0, 'unpriced': 1}
    assert report['cost_per_accepted_usd'] is None and report['withheld_reasons'] == ['unpriced_calls']
