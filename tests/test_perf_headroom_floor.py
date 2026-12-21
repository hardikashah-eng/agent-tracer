"""Headroom for higher-is-better budgets (fps, throughput), where the budget is a floor.

Regression: headroom() treated every budget as a ceiling, so a task running at 30 fps
against a 20 fps floor got 0 headroom (always "tight", higher impact score, PERF-005
warnings), while a task already below its floor got positive headroom.
"""
import pytest

from backend.perf import check_session, load_perf_manifest
from backend.perf.manifest import headroom
from backend.perf.plan import score_diff

MANIFEST = load_perf_manifest({
    'tasks': [
        {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {'fps': 20.0}},
        {'name': 'mixed', 'paths': ['src/mixed'], 'scenarios': ['m1'], 'budgets': {'fps': 20.0, 'lat': 10.0}},
    ],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*'],
})
ROOMY = {'tasks': {'percep': {'metrics': {'fps': 30.0}, 'functions': {'hot_fn': 0.4}},
                   'mixed': {'metrics': {'fps': 30.0, 'lat': 9.5}}}}
AT_FLOOR = {'tasks': {'percep': {'metrics': {'fps': 20.0}, 'functions': {'hot_fn': 0.4}}}}
BELOW_FLOOR = {'tasks': {'percep': {'metrics': {'fps': 15.0}, 'functions': {'hot_fn': 0.4}}}}
HOT_ALLOC = ('--- a/src/percep/a.c\n+++ b/src/percep/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n'
             '+    v.push_back(x);\n+    std::lock_guard<std::mutex> g(m);\n')


def task(name):
    return next(t for t in MANIFEST['tasks'] if t['name'] == name)


def test_floor_budget_headroom_is_measured_against_the_floor():
    floors = MANIFEST['higher_is_better']
    assert headroom(task('percep'), ROOMY, floors) == pytest.approx(1 / 3)  # can lose 10 of 30 fps
    assert headroom(task('percep'), AT_FLOOR, floors) == 0.0
    assert headroom(task('percep'), BELOW_FLOOR, floors) == 0.0
    assert headroom(task('percep'), {'tasks': {'percep': {'metrics': {'fps': 0}}}}, floors) == 0.0
    # The smallest headroom across ceiling and floor budgets wins: lat 9.5 of 10 leaves 5%.
    assert headroom(task('mixed'), ROOMY, floors) == pytest.approx(0.05)


def test_ceiling_budgets_unchanged_without_floor_metrics():
    # Default argument keeps the old ceiling-only behaviour for existing callers.
    assert headroom(task('mixed'), {'tasks': {'mixed': {'metrics': {'lat': 7.0}}}}) == pytest.approx(0.3)


def test_comfortable_fps_task_is_not_tight_and_scores_lower_than_one_at_its_floor():
    roomy = score_diff(HOT_ALLOC, MANIFEST, ROOMY)['impact']['tasks'][0]
    at_floor = score_diff(HOT_ALLOC, MANIFEST, AT_FLOOR)['impact']['tasks'][0]
    below = score_diff(HOT_ALLOC, MANIFEST, BELOW_FLOOR)['impact']['tasks'][0]
    assert not roomy['tight']
    assert at_floor['tight'] and below['tight']
    assert roomy['score'] < at_floor['score'] == below['score']


def test_no_perf005_warning_for_a_task_well_above_its_fps_floor():
    events = [{'seq': 1, 'kind': 'agent.start', 'name': 'agent', 'call_id': None, 'payload': {}},
              {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch', 'call_id': None, 'payload': {'diff': HOT_ALLOC}}]
    roomy = check_session({'id': 'r', 'events': events}, MANIFEST, profile=ROOMY)
    at_floor = check_session({'id': 'f', 'events': events}, MANIFEST, profile=AT_FLOOR)
    assert not any(f['rule'] == 'PERF-005' for f in roomy['findings'])
    assert any(f['rule'] == 'PERF-005' for f in at_floor['findings'])
