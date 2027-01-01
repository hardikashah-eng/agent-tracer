"""build.metrics growth is attributed to the task it names, not to every edited task."""
from backend.perf import check_session, load_perf_manifest
from backend.perf.impact import score_edits
from backend.safety.extract import Edit

MANIFEST = load_perf_manifest({
    'tasks': [
        {'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {'lat': 8.0}},
        {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {'lat': 30.0}},
    ],
    'smoke_scenarios': ['smoke'],
})
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 4.0}}, 'percep': {'metrics': {'lat': 12.0}}}}


def _edit(path, seq=2, added=('    int b = 1;',)):
    return Edit(seq=seq, path=path, component=None, asil='QM', is_test=False, added=list(added), removed=[],
                requirement_ids=[], tool='apply_patch', source='explicit')


def _growth(task, growth=0.3, metric='binary_size', seq=3):
    return {'metric': metric, 'growth': growth, 'task': task, 'seq': seq}


def _static_flags(entry):
    return [f for f in entry['flags'] if f['pattern'] == 'static_growth']


def test_growth_for_unedited_task_does_not_flag_the_edited_task():
    impact = score_edits([_edit('src/brake/a.c')], MANIFEST, PROFILE, static=[_growth('percep')])
    by_task = {t['task']: t for t in impact['tasks']}
    assert _static_flags(by_task['brake']) == []
    assert by_task['brake']['score'] == 0.0


def test_growth_for_unedited_task_routes_that_task():
    impact = score_edits([_edit('src/brake/a.c')], MANIFEST, PROFILE, static=[_growth('percep')])
    by_task = {t['task']: t for t in impact['tasks']}
    assert 'percep' in by_task
    percep = by_task['percep']
    assert len(_static_flags(percep)) == 1
    assert percep['score'] > 0
    assert percep['paths'] == [] and percep['seqs'] == []
    assert percep['scenarios'] == ['p1']


def test_growth_for_edited_task_stays_on_that_task():
    edits = [_edit('src/brake/a.c'), _edit('src/percep/b.c', seq=3)]
    impact = score_edits(edits, MANIFEST, PROFILE, static=[_growth('brake', seq=4)])
    by_task = {t['task']: t for t in impact['tasks']}
    assert len(_static_flags(by_task['brake'])) == 1
    assert _static_flags(by_task['percep']) == []


def test_untagged_or_unknown_task_growth_still_applies_to_every_edited_task():
    edits = [_edit('src/brake/a.c'), _edit('src/percep/b.c', seq=3)]
    for task in (None, 'no_such_task', ['brake']):
        impact = score_edits(edits, MANIFEST, PROFILE, static=[_growth(task, seq=4)])
        assert {t['task'] for t in impact['tasks']} == {'brake', 'percep'}
        assert all(len(_static_flags(t)) == 1 for t in impact['tasks'])


def test_session_check_plans_hil_for_the_task_whose_binary_grew():
    events = [
        {'seq': 1, 'kind': 'agent.start', 'name': 'agent', 'call_id': None, 'payload': {'goal': 'x'}},
        {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch', 'call_id': None, 'payload': {
            'diff': '--- a/src/brake/a.c\n+++ b/src/brake/a.c\n@@ -1,2 +1,2 @@ void f(void)\n-    int a = 1;\n+    int b = 1;\n'}},
        {'seq': 3, 'kind': 'build.metrics', 'name': 'build', 'call_id': None, 'payload': {
            'task': 'percep', 'metrics': {'binary_size': {'baseline': 100, 'candidate': 110}}}},
    ]
    result = check_session({'id': 's', 'events': events}, MANIFEST, profile=PROFILE)
    by_task = {t['task']: t for t in result['impact']['tasks']}
    assert _static_flags(by_task['brake']) == []
    assert len(_static_flags(by_task['percep'])) == 1
    assert 'p1' in result['plan']['scenarios']
    assert 'percep' in result['plan']['affected_tasks']
    assert result['plan']['tier'] == 'medium'


def test_growth_without_code_edits_scores_nothing():
    test_only = Edit(seq=2, path='tests/test_a.py', component=None, asil='QM', is_test=True, added=['x = 1'],
                     removed=[], requirement_ids=[], tool='apply_patch', source='explicit')
    for edits in ([], [test_only]):
        impact = score_edits(edits, MANIFEST, PROFILE, static=[_growth('percep')])
        assert impact['tasks'] == [] and impact['score'] == 0.0
