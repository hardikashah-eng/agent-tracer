"""Regression tests for the PERF-002 report: budget direction for worst-case metrics, profile-diff
entries without a numeric delta, and the threshold unit in the inconclusive message."""
from backend.perf import check_session, load_perf_manifest
from backend.perf.stats import budget_value, format_mover_delta, mover_delta

DIFF = '--- a/src/cam/a.c\n+++ b/src/cam/a.c\n@@ -1,2 +1,3 @@ void other_fn(void)\n+    v.push_back(x);\n'


def manifest(**over):
    return load_perf_manifest({
        'tasks': [{'name': 'cam', 'paths': ['src/cam'], 'scenarios': ['c1'],
                   'budgets': {'peak_fps': 25.0, 'lat': 30.0}}],
        'higher_is_better': ['fps', 'peak_fps'], **over})


def session(metrics, profile_diff=None):
    events = [{'seq': 1, 'kind': 'agent.start', 'name': 'a', 'payload': {}},
              {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch', 'payload': {'diff': DIFF}},
              {'seq': 3, 'kind': 'build.completed', 'name': 'build', 'payload': {'build': 'b1'}},
              {'seq': 4, 'kind': 'hil.plan', 'name': 'harness', 'payload': {'tier': 'medium'}},
              {'seq': 5, 'kind': 'hil.result', 'name': 'hil', 'payload': {
                  'rig': 'r1', 'hardware': 'orin-x', 'build': 'b1', 'scenarios': ['c1'], 'repetitions': 5,
                  'outputs_match': True, 'metrics': {'cam': metrics}, 'profile_diff': profile_diff or []}}]
    return {'id': 's', 'events': events}


def titled(report, title):
    return [f for f in report['findings'] if f['title'] == title]


def test_budget_value_worst_run_follows_metric_direction():
    assert budget_value('peak_mem', [10, 30, 20]) == 30
    assert budget_value('peak_fps', [30, 20, 25], higher_is_better=True) == 20
    assert budget_value('max_throughput', [5, 4, 6], higher_is_better=True) == 4
    assert budget_value('fps', [30, 20, 25], higher_is_better=True) == 25  # mean, unchanged
    assert budget_value('peak_fps', []) is None


def test_slowest_run_breaks_a_peak_fps_floor():
    # One run of five drops to 20 fps against a 25 fps floor: the worst run must be the slowest.
    report = check_session(session({'peak_fps': {'baseline': [30.0] * 5, 'candidate': [30, 20, 30, 30, 30]}}),
                           manifest())
    over = titled(report, 'cam peak_fps over budget')
    assert over and over[0]['severity'] == 'blocker' and 'peak_fps is 20' in over[0]['observation']
    row = next(a for a in report['hil']['analysis'] if a['metric'] == 'peak_fps')
    assert row['budget_value'] == 20 and row['budget_broken']


def test_fast_peak_fps_runs_stay_within_the_floor():
    report = check_session(session({'peak_fps': {'baseline': [30.0] * 5, 'candidate': [30.0, 29.9, 30.1, 30.0, 30.0]}}),
                           manifest())
    assert not titled(report, 'cam peak_fps over budget')


def test_profile_diff_without_a_numeric_delta_does_not_crash_the_report():
    regressed = {'lat': {'baseline': [10.0, 10.1, 9.9, 10.0, 10.0], 'candidate': [12.0, 12.1, 11.9, 12.0, 12.0]}}
    diff = [{'task': 'cam', 'function': 'no_delta'},
            {'task': 'cam', 'function': 'text_delta', 'delta_pct': '12.5'},
            {'task': 'cam', 'function': 'bad_delta', 'delta_pct': 'n/a'},
            {'task': 'cam', 'function': 'big', 'delta_pct': 40}]
    report = check_session(session(regressed, diff), manifest())
    finding = titled(report, 'cam lat regressed')[0]
    assert 'top movers: big +40.0%, text_delta +12.5%' in finding['observation']
    assert 'n/a' in finding['observation']


def test_mover_delta_helpers():
    assert mover_delta({'delta_pct': 1.25}) == 1.25
    assert mover_delta({'delta_pct': '-3'}) == -3.0
    for bad in (None, 'x', True, float('nan'), float('inf'), [1]):
        assert mover_delta({'delta_pct': bad}) is None
    assert mover_delta({}) is None
    assert format_mover_delta({'delta_pct': 1.25}) == '+1.2%'
    assert format_mover_delta({}) == 'n/a'


def test_inconclusive_message_prints_the_threshold_as_a_percent():
    noisy = {'lat': {'baseline': [10.0, 10.5, 9.5, 10.0, 10.0], 'candidate': [10.0, 11.5, 9.0, 10.8, 9.9]}}
    report = check_session(session(noisy), manifest())
    finding = titled(report, 'cam lat inconclusive')[0]
    assert 'straddles the 3% threshold' in finding['observation']


def test_suggestions_accept_text_or_missing_profile_deltas():
    from backend.perf.suggest import suggest_for_diff
    hot = '--- a/src/cam/a.c\n+++ b/src/cam/a.c\n@@ -1,2 +1,3 @@ void hot_fn(void)\n+    printf("x=%d", x);\n'
    m = {'tasks': [{'name': 'cam', 'paths': ['src/cam'], 'scenarios': ['c1'], 'budgets': {'lat': 8.0}}]}
    p = {'tasks': {'cam': {'metrics': {'lat': 7.0}, 'functions': {'hot_fn': 0.4}}}}
    text = suggest_for_diff(hot, m, p, profile_diff=[{'function': 'hot_fn', 'delta_pct': '15'}])
    assert text['suggestions'][0]['target_reason'] == 'HIL profile: hot_fn +15.0%'
    missing = suggest_for_diff(hot, m, p, profile_diff=[{'function': 'hot_fn'}])
    assert not any(s['targeted'] for s in missing['suggestions'])
