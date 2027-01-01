"""Replay contracts and request matching use JSON equality: true/false never equal 1/0.

No FastAPI import: this exercises backend.replay directly.
"""
import pytest

from backend.replay import RecordedTools, evaluate, intervention, replay_workflow


def _fixture(response, equals, path=('success',), arguments=None):
    return dict(schema_version=1,
                calls=[dict(call_id='c1', name='tool', arguments=arguments or {}, response=response, error=False)],
                assertions=[dict(call_id='c1', path=list(path), equals=equals)])


@pytest.mark.parametrize('response,equals,path', [
    ({'success': 1}, True, ('success',)),
    ({'success': 0}, False, ('success',)),
    ({'count': True}, 1, ('count',)),
    ({'count': False}, 0, ('count',)),
    ({'ok': 1.0}, True, ('ok',)),
    ({'flags': [1, 0]}, [True, False], ('flags',)),
    ({'result': {'passed': 1}}, {'passed': True}, ('result',)),
])
def test_bool_and_number_do_not_satisfy_each_other(response, equals, path):
    report = evaluate(_fixture(response, equals, path))
    assert report['passed'] is False
    assert report['assertions'][0]['passed'] is False


@pytest.mark.parametrize('response,equals,path', [
    ({'success': True}, True, ('success',)),
    ({'success': False}, False, ('success',)),
    ({'count': 1}, 1.0, ('count',)),
    ({'result': {'items': [1, 'a', None]}}, {'items': [1, 'a', None]}, ('result',)),
])
def test_same_json_values_still_pass(response, equals, path):
    assert evaluate(_fixture(response, equals, path))['passed'] is True


def test_intervention_from_true_to_one_changes_the_outcome():
    report = intervention(_fixture({'success': True}, True), 'c1', {'success': 1})
    assert report['baseline']['passed'] is True
    assert report['variant']['passed'] is False
    assert report['outcome_changed'] is True


def test_recorded_request_with_true_is_not_matched_by_one():
    tools = RecordedTools([dict(call_id='c1', name='run', arguments={'dry_run': True}, response={}, error=False)])
    with pytest.raises(ValueError, match='differ from recording'):
        tools.call('run', {'dry_run': 1})


def test_replay_workflow_still_matches_equal_requests():
    fixture = _fixture({'success': True}, True, arguments={'n': 2, 'dry_run': False})
    assert replay_workflow(fixture, lambda t: t.call('tool', {'n': 2.0, 'dry_run': False})) == {'success': True}


def test_json_equal_rules():
    from backend.replay import json_equal

    assert json_equal(True, True) and not json_equal(True, 1) and not json_equal(0, False)
    assert json_equal(1, 1.0) and json_equal({'a': [1]}, {'a': [1]})
    assert not json_equal({'a': 1}, {'a': 1, 'b': 2}) and not json_equal([1], [1, 2])
    assert not json_equal({'a': 1}, [1]) and not json_equal(None, False)
