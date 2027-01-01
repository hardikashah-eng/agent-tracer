"""Infrastructure cohorts: runs missing a field never join the cohort whose value is the string 'None'."""
import pytest

from backend.infrastructure import correlate
from backend.tracer import Session


def run(sid, status, metadata, queue_wait_ms=None):
    events = []
    if queue_wait_ms is not None:
        events.append({'seq': 1, 'ts': 1.0, 'kind': 'infra.metrics', 'name': 'worker',
                       'payload': {'queue_wait_ms': queue_wait_ms}})
    return Session(id=sid, status=status, metadata=metadata, events=events)


def group(report, field, value):
    return next(g for g in report['groups'] if g['field'] == field and g['value'] == value)


def test_missing_field_does_not_join_literal_none_cohort():
    labelled = run('labelled', 'completed', {'bsp_version': 'None', 'scenario_id': 's1'}, queue_wait_ms=10)
    missing = run('missing', 'failed', {'scenario_id': 's1'}, queue_wait_ms=990)
    null = run('null', 'failed', {'bsp_version': None, 'scenario_id': 's1'})
    report = correlate([labelled, missing, null])

    cohort = group(report, 'bsp_version', 'None')
    assert cohort['session_ids'] == ['labelled']
    assert (cohort['runs'], cohort['failed'], cohort['failure_rate']) == (1, 0, 0)
    assert cohort['timing']['queue_wait_ms']['samples'] == 1
    assert cohort['timing']['queue_wait_ms']['mean'] == 10
    # Fields every run carries are unaffected.
    assert group(report, 'scenario_id', 's1')['session_ids'] == ['labelled', 'missing', 'null']


def test_runs_without_any_value_form_no_cohort():
    report = correlate([run('a', 'failed', {}), run('b', 'completed', {'node_id': None})])
    assert report['groups'] == []
    assert report['included_runs'] == 2


@pytest.mark.parametrize('value, label', [('worker-01', 'worker-01'), (7, '7'), (0, '0'), (False, 'False')])
def test_present_values_still_group(value, label):
    report = correlate([run('a', 'failed', {'node_id': value}), run('b', 'completed', {})])
    cohort = group(report, 'node_id', label)
    assert cohort['session_ids'] == ['a'] and cohort['failure_rate'] == 1


def test_infrastructure_route_excludes_missing_runs_from_none_cohort():
    pytest.importorskip('fastapi')
    from fastapi.testclient import TestClient
    from backend.main import app, tracer

    labelled = tracer.create({'node_id': 'None'})
    missing = tracer.create({})
    try:
        tracer.emit(labelled, 'agent.completed', 'agent')
        tracer.emit(missing, 'agent.failed', 'agent')
        with TestClient(app) as client:
            groups = client.get('/api/infrastructure').json()['groups']
        cohort = next(g for g in groups if g['field'] == 'node_id' and g['value'] == 'None')
        assert missing.id not in cohort['session_ids']
        assert labelled.id in cohort['session_ids']
    finally:
        tracer.sessions.pop(labelled.id, None)
        tracer.sessions.pop(missing.id, None)
