"""POST /api/advisor/verification/evaluate answers 422, not 500, for a plan evaluate_plan cannot use.

The route only checked that experiment_id was text and primary_metric/design were objects. A plan
missing primary_metric.name or design.pairs_required raised KeyError, a non-numeric
expected_delta_per_task raised TypeError, and a NaN/Infinity (accepted by Python's json in request
bodies) was copied into the result, which then could not be rendered as JSON: all 500s.
The first tests need no FastAPI; the API test runs in CI.
"""
import copy
import json

import pytest

from backend.advisor.verify import evaluate_plan
from backend.plan_input import plan_problems

PLAN = {'experiment_id': 'exp-x', 'recommendation_id': 'failure_loop:get_issue',
        'primary_metric': {'name': 'input_tokens', 'expected_delta_per_task': 12.5},
        'design': {'pairs_required': 5}}

# Two tasks with both arms, so evaluate_plan reaches every field it reads (pairing, interval, verdict).
ROWS = [{'metadata': {'experiment_id': 'exp-x', 'arm': arm, 'task_id': task}, 'task_key': task,
         'success': True, 'input_tokens': tokens}
        for task, base in (('t1', 100), ('t2', 140)) for arm, tokens in (('baseline', base), ('variant', base - 60))]


def _with(path, value):
    plan = copy.deepcopy(PLAN)
    *parents, leaf = path
    target = plan
    for key in parents:
        target = target[key]
    if value is _DROP:
        target.pop(leaf)
    else:
        target[leaf] = value
    return plan


_DROP = object()

BAD = [
    (('primary_metric', 'name'), _DROP, 'primary_metric.name'),
    (('primary_metric', 'name'), ['input_tokens'], 'primary_metric.name'),
    (('primary_metric', 'expected_delta_per_task'), _DROP, 'primary_metric.expected_delta_per_task'),
    (('primary_metric', 'expected_delta_per_task'), '12', 'primary_metric.expected_delta_per_task'),
    (('primary_metric', 'expected_delta_per_task'), float('nan'), 'primary_metric.expected_delta_per_task'),
    (('primary_metric', 'expected_delta_per_task'), float('inf'), 'primary_metric.expected_delta_per_task'),
    (('primary_metric', 'expected_delta_per_task'), True, 'primary_metric.expected_delta_per_task'),
    (('design', 'pairs_required'), _DROP, 'design.pairs_required'),
    (('design', 'pairs_required'), 'five', 'design.pairs_required'),
    (('design', 'pairs_required'), float('-inf'), 'design.pairs_required'),
    (('recommendation_id',), float('nan'), 'recommendation_id'),
    (('recommendation_id',), {'id': 1}, 'recommendation_id'),
    (('experiment_id',), 7, 'experiment_id'),
    (('primary_metric',), [], 'primary_metric'),
    (('design',), None, 'design'),
]


def _evaluates_to_json(plan):
    """What the route did on main: evaluate, then render the way Starlette's JSONResponse does."""
    return json.dumps(evaluate_plan(plan, ROWS), allow_nan=False)


def test_generated_shaped_plan_has_no_problems_and_still_evaluates():
    assert plan_problems(PLAN) == []
    assert json.loads(_evaluates_to_json(PLAN))['pairs_observed'] == 2
    assert plan_problems({**PLAN, 'recommendation_id': None}) == []
    big = _with(('design', 'pairs_required'), 10 ** 400)  # a big JSON int is a valid number, not an overflow
    assert plan_problems(big) == []


@pytest.mark.parametrize('path, value, field', BAD)
def test_each_unusable_field_is_named(path, value, field):
    assert plan_problems(_with(path, value)) == [field]


@pytest.mark.parametrize('path, value, field', [c for c in BAD[:11] if c[1] is not True])
def test_the_flagged_plans_are_the_ones_that_crashed_evaluation(path, value, field):
    # These all passed the old route check and then raised (KeyError, TypeError, or NaN rendering).
    plan = _with(path, value)
    assert isinstance(plan['experiment_id'], str) and isinstance(plan['primary_metric'], dict) \
        and isinstance(plan['design'], dict)
    with pytest.raises((KeyError, TypeError, ValueError)):
        _evaluates_to_json(plan)


def test_non_object_plan_and_empty_plan():
    assert plan_problems(None) == ['plan']
    assert plan_problems({}) == ['experiment_id', 'primary_metric', 'design']


def test_api_answers_422_naming_fields_without_echoing_the_plan():
    pytest.importorskip('fastapi')
    pytest.importorskip('httpx')
    from fastapi.testclient import TestClient
    from backend.main import app

    secret = 'do-not-echo-' + 'x' * 8
    with TestClient(app) as client:
        url = '/api/advisor/verification/evaluate'
        missing = client.post(url, json={'plan': {'experiment_id': secret, 'primary_metric': {}, 'design': {}}})
        assert missing.status_code == 422
        assert 'primary_metric.name' in missing.json()['detail'] and 'design.pairs_required' in missing.json()['detail']
        assert secret not in missing.text
        # NaN is not JSON, but Python's parser accepts it; send the raw text as a client would.
        raw = ('{"plan": {"experiment_id": "exp-x", "recommendation_id": NaN, '
               '"primary_metric": {"name": "input_tokens", "expected_delta_per_task": Infinity}, '
               '"design": {"pairs_required": 5}}}')
        nan = client.post(url, content=raw, headers={'Content-Type': 'application/json'})
        assert nan.status_code == 422
        assert 'recommendation_id' in nan.json()['detail']
        assert 'primary_metric.expected_delta_per_task' in nan.json()['detail']
        assert client.post(url, json={'plan': _with(('primary_metric', 'expected_delta_per_task'), '12')}).status_code == 422
        ok = client.post(url, json={'plan': PLAN})
        assert ok.status_code == 200 and ok.json()['verdict'] == 'insufficient_data'
