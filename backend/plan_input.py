"""Checks a verification plan sent to POST /api/advisor/verification/evaluate before it is evaluated.

`advisor.verify.evaluate_plan` reads `primary_metric.name`, `primary_metric.expected_delta_per_task`
and `design.pairs_required`, and copies `recommendation_id` into its result. A plan missing one of
them, or holding the wrong type, raised KeyError or TypeError inside the route (a 500), and a
NaN or Infinity (Python's json accepts them in request bodies) was copied into the result, which
then failed to render as JSON (another 500). Those plans are client errors: the route answers 422.
"""
from __future__ import annotations

import math


def _number(value) -> bool:
    """A real, finite JSON number; bools are not numbers here, and big ints are fine."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    return not isinstance(value, float) or math.isfinite(value)


def plan_problems(plan) -> list[str]:
    """Names of the plan fields that are missing or invalid; empty when evaluate_plan can use the plan."""
    if not isinstance(plan, dict):
        return ['plan']
    problems = [] if isinstance(plan.get('experiment_id'), str) else ['experiment_id']
    rec_id = plan.get('recommendation_id')
    if rec_id is not None and not isinstance(rec_id, str):
        problems.append('recommendation_id')
    metric = plan.get('primary_metric')
    if not isinstance(metric, dict):
        problems.append('primary_metric')
    else:
        if not isinstance(metric.get('name'), str):
            problems.append('primary_metric.name')
        if not _number(metric.get('expected_delta_per_task')):
            problems.append('primary_metric.expected_delta_per_task')
    design = plan.get('design')
    if not isinstance(design, dict):
        problems.append('design')
    elif not _number(design.get('pairs_required')):
        problems.append('design.pairs_required')
    return problems
