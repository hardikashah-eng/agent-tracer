"""A metadata key whose value is None (JSON null) is unknown, not recorded."""
from backend.infrastructure import FIELDS, correlate, experiment_plan
from backend.tracer import Session


def run(sid, status, metadata):
    return Session(id=sid, status=status, metadata=metadata)


def test_all_null_metadata_counts_as_missing():
    nulls = run('a', 'failed', dict.fromkeys(FIELDS))
    absent = run('b', 'completed', {})
    report = correlate([nulls, absent])
    assert report['missing_metadata_runs'] == 2
    assert report['groups'] == []


def test_matched_dimensions_label_null_as_unknown():
    a = run('a', 'failed', {'node_id': 'n1', 'bsp_version': None})
    b = run('b', 'completed', {'node_id': 'n1'})
    group = next(g for g in correlate([a, b])['groups'] if g['field'] == 'node_id')
    assert group['matched_dimensions']['bsp_version'] == ['unknown']
    assert all('None' not in values for values in group['matched_dimensions'].values())


def test_matched_dimensions_keep_falsy_recorded_values():
    a = run('a', 'failed', {'node_id': 'n1', 'bsp_version': 0, 'scenario_id': ''})
    group = next(g for g in correlate([a])['groups'] if g['field'] == 'node_id')
    assert group['matched_dimensions']['bsp_version'] == ['0']
    assert group['matched_dimensions']['scenario_id'] == ['']


def test_experiment_plan_not_controlled_when_dimensions_are_null():
    base = dict.fromkeys(FIELDS)
    baseline = run('a', 'failed', {**base, 'node_id': 'n1'})
    candidate = run('b', 'completed', {**base, 'node_id': 'n2'})
    plan = experiment_plan(baseline, candidate)
    assert plan['changed_dimensions'] == {'node_id': ['n1', 'n2']}
    assert plan['controlled'] is False


def test_experiment_plan_controlled_when_every_dimension_is_recorded():
    base = {k: f'{k}-1' for k in FIELDS}
    plan = experiment_plan(run('a', 'failed', base), run('b', 'completed', {**base, 'node_id': 'n2'}))
    assert plan['controlled'] is True
