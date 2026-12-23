"""A HIL run that measured nothing must not clear a change that needs HIL.

The PERF gate accepted any hil.result on a target rig for the final build as valid
evidence, then judged only the metrics it carried. A run with no candidate samples
(empty metrics, an empty task, or main-only samples) therefore produced no finding and
the verdict was PASS; a metric with candidate samples but no main samples was dropped
from the report without a word.
"""
from backend.perf import check_session, load_perf_manifest, to_markdown

MANIFEST = load_perf_manifest({
    'tasks': [
        {'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'], 'budgets': {'lat': 8.0}},
        {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {'lat': 30.0}},
    ],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*'], 'full_suite_paths': ['src/core/*'],
})
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.2}, 'functions': {'hot_fn': 0.4}},
                     'percep': {'metrics': {'lat': 12.0}}}}
HOT = ('--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n'
       '+    v.push_back(x);\n+    std::lock_guard<std::mutex> g(m);\n')
CORE = '--- a/src/core/x.c\n+++ b/src/core/x.c\n@@ -1,1 +1,1 @@\n-int a;\n+int b;\n'
SCENARIOS = ['smoke', 'b1', 'b2', 'p1']
STEADY = [7.0, 7.01, 6.99, 7.0, 7.01, 6.99, 7.0, 7.01, 6.99, 7.0]


def run(metrics, diff=HOT, **kw):
    events = [
        {'seq': 1, 'kind': 'agent.start', 'name': 'agent', 'payload': {}},
        {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch', 'payload': {'diff': diff}},
        {'seq': 3, 'kind': 'build.completed', 'name': 'build', 'payload': {'build': 'b1'}},
        {'seq': 4, 'kind': 'hil.plan', 'name': 'harness', 'payload': {}},
        {'seq': 5, 'kind': 'hil.result', 'name': 'hil', 'payload': {
            'rig': 'r1', 'hardware': 'orin-x', 'build': 'b1', 'scenarios': SCENARIOS, 'repetitions': 10,
            'outputs_match': True, 'metrics': metrics}},
    ]
    return check_session({'id': 't', 'events': events}, MANIFEST, profile=PROFILE, **kw)


def titles(report, severity):
    return [(f['rule'], f['title']) for f in report['findings'] if f['severity'] == severity]


def test_run_without_metrics_blocks_a_change_that_needs_hil():
    for metrics in ({}, {'brake': {}}, {'brake': {'lat': {'baseline': [], 'candidate': []}}}):
        report = run(metrics)
        assert report['plan']['hil_required']
        assert report['verdict'] == 'fail'
        assert ('PERF-001', 'No HIL measurements for brake') in titles(report, 'blocker')


def test_main_only_samples_block():
    report = run({'brake': {'lat': {'baseline': STEADY}}})
    assert report['verdict'] == 'fail'
    assert titles(report, 'blocker') == [('PERF-001', 'No HIL measurements for brake')]


def test_measuring_another_task_does_not_cover_the_affected_one():
    report = run({'percep': {'lat': {'baseline': STEADY, 'candidate': STEADY}}})
    assert report['verdict'] == 'fail'
    assert ('PERF-001', 'No HIL measurements for brake') in titles(report, 'blocker')


def test_full_suite_change_with_no_measurements_blocks():
    report = run({}, diff=CORE)
    assert report['plan']['tier'] == 'full' and report['impact']['tasks'] == []
    assert report['verdict'] == 'fail'
    assert ('PERF-001', 'HIL result has no measurements') in titles(report, 'blocker')
    assert run({'brake': {'lat': {'baseline': STEADY, 'candidate': STEADY}}}, diff=CORE)['verdict'] == 'no_runtime_impact'


def test_candidate_without_main_is_reported_not_dropped():
    report = run({'brake': {'lat': {'candidate': [7.9] * 10}}})
    assert report['hil']['analysis'][0]['decision'] == 'no_baseline'
    assert ('PERF-002', 'brake lat not compared with main') in titles(report, 'warning')
    assert report['verdict'] == 'pass'  # within budget; the budget is still the only check that ran
    assert run({'brake': {'lat': {'candidate': [7.9] * 10}}}, strict=True)['verdict'] == 'fail'
    assert 'not compared with main' in to_markdown(report)


def test_metric_measured_only_on_main_is_reported():
    report = run({'brake': {'lat': {'baseline': STEADY, 'candidate': STEADY}, 'jitter': {'baseline': STEADY}}})
    assert ('PERF-002', 'brake jitter not measured on the candidate') in titles(report, 'warning')
    assert report['verdict'] == 'pass'


def test_complete_measurements_are_unchanged():
    report = run({'brake': {'lat': {'baseline': STEADY, 'candidate': STEADY}}})
    assert report['verdict'] == 'pass'
    assert not [f for f in report['findings'] if f['rule'] in ('PERF-001', 'PERF-002')]


def test_unmeasured_run_is_not_flagged_when_hil_is_not_required():
    plain = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,1 +1,1 @@ void cold(void)\n-int a = 1;\n+int b = 1;\n'
    report = run({}, diff=plain)
    assert not report['plan']['hil_required']
    assert report['verdict'] == 'pass'
    assert not [f for f in report['findings'] if f['rule'] == 'PERF-001' and f['severity'] != 'info']
