"""A verification result whose baseline mean is 0 has relative_change None; the Markdown report must still render."""
from backend.advisor.report import _md_extras
from backend.advisor.verify import evaluate_plan

PLAN = {'experiment_id': 'exp-high_error_rate-0', 'recommendation_id': 'high_error_rate:search',
        'design': {'pairs_required': 5}, 'primary_metric': {'name': 'tool_failures', 'expected_delta_per_task': 1.0}}


def _rows(variant_failures):
    return [{'metadata': {'experiment_id': PLAN['experiment_id'], 'arm': arm, 'task_id': task}, 'task_key': task,
             'success': True, 'tool_failures': 0 if arm == 'baseline' else variant_failures}
            for task in ('a', 'b', 'c') for arm in ('baseline', 'variant')]


def _report(result):
    plan = {**PLAN, 'title': 'Verify: fix search', 'hypothesis': 'h', 'intervention': {'change': 'c'},
            'primary_metric': {**PLAN['primary_metric'], 'baseline_mean': 0.0, 'baseline_sd': 0.0},
            'design': {**PLAN['design'], 'type': 'paired', 'sizing_basis': 'default', 'tasks': ['a', 'b', 'c']},
            'guardrails': [], 'tagging': {}, 'result': result}
    return {'verification_plans': [plan]}


def test_zero_baseline_result_has_no_relative_change():
    result = evaluate_plan(PLAN, _rows(0))
    assert result['verdict'] == 'inconclusive'
    assert result['relative_change'] is None


def test_markdown_renders_zero_baseline_result():
    for failures in (0, 2):
        text = '\n'.join(_md_extras(_report(evaluate_plan(PLAN, _rows(failures)))))
        assert 'relative change n/a: baseline mean is 0' in text
        assert 'over 3 pairs' in text


def test_markdown_keeps_signed_percent_when_defined():
    result = {'verdict': 'confirmed', 'explanation': 'ok', 'pairs_observed': 4, 'mean_delta': -10.0,
              'ci95': [-15.0, -5.0], 'relative_change': -0.25}
    text = '\n'.join(_md_extras(_report(result)))
    assert '-25%) over 4 pairs' in text
