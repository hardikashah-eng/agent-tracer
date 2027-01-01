"""PERF-006: an extra, unlisted scenario in a HIL run must not hide skipped manifest scenarios."""
from backend.perf import check_session, load_perf_manifest

MANIFEST = load_perf_manifest({
    'tasks': [
        {'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'], 'budgets': {'lat': 8.0}},
        {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1']},
    ],
    'smoke_scenarios': ['smoke'], 'target_hardware': ['orin*'],
})
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.2}, 'functions': {'hot_fn': 0.4}}}}
HOT_ALLOC = '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n+    v.push_back(x);\n'
SAMPLES = [7.0, 7.02, 6.98, 7.0, 7.02]


def _session(scenarios, plan=False):
    events = [{'kind': 'agent.start', 'name': 'agent', 'payload': {'goal': 'x'}},
              {'kind': 'file.edit', 'name': 'apply_patch', 'payload': {'diff': HOT_ALLOC}},
              {'kind': 'build.completed', 'name': 'build', 'payload': {'build': 'b1'}}]
    if plan:
        events.append({'kind': 'hil.plan', 'name': 'harness', 'payload': {'tier': 'medium'}})
    events.append({'kind': 'hil.result', 'name': 'hil', 'payload': {
        'rig': 'r1', 'hardware': 'orin-x', 'build': 'b1', 'scenarios': list(scenarios), 'repetitions': 5,
        'outputs_match': True, 'metrics': {'brake': {'lat': {'baseline': SAMPLES, 'candidate': SAMPLES}}}}})
    for seq, e in enumerate(events, 1):
        e.update(seq=seq, call_id=None)
    return {'id': 't', 'events': events}


def _scope(report):
    return [f for f in report['findings'] if f['title'] == 'Reduced HIL scope without a recorded rationale']


def test_extra_scenario_does_not_hide_a_skipped_one():
    # p1 is skipped; boot_check is not in the manifest and must not count toward full scope.
    report = check_session(_session(['smoke', 'b1', 'b2', 'boot_check']), MANIFEST, profile=PROFILE, strict=True)
    found = _scope(report)
    assert len(found) == 1
    assert found[0]['observation'].startswith('3 of 4 scenarios ran')
    assert report['verdict'] == 'fail'  # strict mode fails on the warning


def test_reduced_scope_without_extras_still_flagged():
    found = _scope(check_session(_session(['smoke', 'b1', 'b2']), MANIFEST, profile=PROFILE))
    assert len(found) == 1 and found[0]['observation'].startswith('3 of 4 scenarios ran')


def test_full_scope_plus_extras_is_not_flagged():
    report = check_session(_session(['smoke', 'b1', 'b2', 'p1', 'boot_check']), MANIFEST, profile=PROFILE, strict=True)
    assert _scope(report) == []
    assert report['verdict'] == 'pass'


def test_recorded_plan_still_explains_reduced_scope():
    report = check_session(_session(['smoke', 'b1', 'b2', 'boot_check'], plan=True), MANIFEST, profile=PROFILE)
    assert _scope(report) == []
