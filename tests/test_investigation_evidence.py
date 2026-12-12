from fastapi.testclient import TestClient

from backend.main import app
from backend.otlp import parse_otlp
from backend.trace_timing import timing_report
from backend.tracer import tracer


def recorded(name='same display name'):
    s = tracer.create({'display_name': name, 'model': 'recorded'})
    start = tracer.emit(s, 'tool.before', 'lookup', {'arguments': {'text': 'synthetic'}})
    tracer.emit(s, 'tool.after', 'lookup', {'success': True})
    return s, start['call_id']


def test_preview_lists_effects_without_running_evaluator(monkeypatch):
    source, cid = recorded()
    _, absent = recorded()

    def must_not_evaluate(*_args, **_kwargs):
        raise AssertionError('the replay evaluator was called')

    monkeypatch.setattr('backend.replay.evaluate', must_not_evaluate)
    req = {'assertions': [{'call_id': cid, 'path': ['success'], 'equals': True}],
           'call_id': cid, 'replacement': {'success': False}}
    with TestClient(app) as c:
        url = f'/api/sessions/{source.id}/intervention-plan'
        response = c.post(url, json=req)
        assert response.status_code == 200
        assert response.json()['external_calls'] == 0
        assert response.json()['calls'] == [{'call_id': cid, 'name': 'lookup', 'action': 'replace'}]
        assert c.post(url, json={**req, 'call_id': absent}).status_code == 422
        tracer.emit(source, 'tool.before', 'unfinished', {'arguments': {}})
        assert c.post(url, json=req).status_code == 422


def test_saved_comparison_is_stable_when_current_trace_changes_or_labels_collide():
    source, _ = recorded()
    peer, _ = recorded()
    with TestClient(app) as c:
        pin = c.post(f'/api/comparison-baselines/{source.id}').json()['baseline_pin']
        with tracer.lock:
            source.metadata['model'] = 'new'
        tracer.emit(source, 'tool.before', 'extra', {'arguments': {}})
        recorded()
        report = c.get('/api/compare', params={'baseline_pin': pin, 'candidate': peer.id}).json()
        assert report['first_divergence'] is None
        assert report['metadata_differences'] == {}
        assert report['baseline_id'] == source.id
        assert report['baseline_pin'] == pin
        current = c.get('/api/compare', params={'baseline': source.id, 'candidate': peer.id}).json()
        assert current['first_divergence'] is not None
        assert current['metadata_differences']['model'] == ['new', 'recorded']


def test_exporter_skew_never_creates_duration_between_resources():
    def resource(sid, start, parent=None):
        span = {'traceId': '1' * 32, 'spanId': sid * 16,
                'startTimeUnixNano': str(start), 'endTimeUnixNano': str(start + 500_000),
                'attributes': [{'key': 'gen_ai.operation.name', 'value': {'stringValue': 'execute_tool'}}]}
        if parent:
            span['parentSpanId'] = parent * 16
        return {'scopeSpans': [{'spans': [span]}]}

    [events] = parse_otlp({'resourceSpans': [resource('a', 2_500_000), resource('b', 1_000_000, 'a')]})
    report = timing_report(events)
    assert {r['start_clock_domain'] for r in report['calls']} == {'otlp-resource:0', 'otlp-resource:1'}
    assert [r['elapsed_ms'] for r in report['calls']] == [.5, .5]
    assert report['cross_clock_wait_ms'] is None
    events[-1]['clock_domain'] = 'different'
    assert timing_report(events)['calls'][-1]['unknown_reason'] == 'different-clock-domains'


def test_local_same_clock_and_negative_elapsed():
    source, _ = recorded()
    with TestClient(app) as c:
        report = c.get(f'/api/sessions/{source.id}/trace-timing').json()
    assert report['calls'][0]['elapsed_ms'] >= 0
    source.events[-1]['source_time_ns'] = '1'
    after = timing_report(source.events)['calls'][0]
    assert after['elapsed_ms'] is None and after['unknown_reason'] == 'clock-went-backward'
