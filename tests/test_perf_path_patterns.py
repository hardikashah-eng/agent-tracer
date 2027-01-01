"""Perf manifest path patterns are normalised like edit paths.

Edit paths go through ``normalize_path`` ("./src/a.c", "/src/a.c" and "src\\a.c" all become
"src/a.c"), but the manifest's task ``paths``, ``protected_paths`` and ``full_suite_paths`` were
matched as written. A pattern such as "./src/brake" then matched nothing: the task was never
scored, the HIL plan said "none", and an edit to "./perf/*" budgets raised no PERF-004 blocker.
No FastAPI import, so this runs without it.
"""
import pytest

from backend.perf import check_session, load_perf_manifest
from backend.perf.manifest import matches, tasks_for
from backend.perf.plan import score_diff

RISKY = ('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -1,2 +1,3 @@ void compute_torque(void)\n'
         ' void compute_torque(void) {\n+    float *buf = malloc(1024);\n     step();\n')
SPELLINGS = ['src/brake', 'src/brake/', './src/brake', './src/brake/*', '/src/brake/*', 'src\\brake\\*', '.\\src\\brake']


@pytest.mark.parametrize('pattern', SPELLINGS)
def test_pattern_spellings_match_the_same_files(pattern):
    assert matches('src/brake/torque.c', [pattern])
    assert matches('./src/brake/torque.c', [pattern])
    assert not matches('src/brakes/torque.c', [pattern])
    assert not matches('other/src/brake/torque.c', [pattern])


@pytest.mark.parametrize('pattern', SPELLINGS)
def test_task_with_dotted_or_absolute_pattern_is_scored(pattern):
    manifest = {'tasks': [{'name': 'brake_10ms', 'paths': [pattern], 'scenarios': ['brake_highway']}]}
    expected = score_diff(RISKY, {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['brake_highway']}]})
    result = score_diff(RISKY, manifest)
    assert result['impact']['score'] > 0
    assert result['impact'] == expected['impact']
    assert result['plan'] == expected['plan']
    assert [t['name'] for t in tasks_for('src/brake/torque.c', load_perf_manifest(manifest))] == ['brake_10ms']


def test_full_suite_path_with_leading_dot_forces_the_full_suite():
    manifest = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['brake_highway']}],
                'smoke_scenarios': ['smoke'], 'full_suite_paths': ['./src/brake/torque.c']}
    plan = score_diff(RISKY, manifest)['plan']
    assert plan['hil_required'] and 'brake_highway' in plan['scenarios']
    assert plan == score_diff(RISKY, dict(manifest, full_suite_paths=['src/brake/torque.c']))['plan']


def test_protected_path_with_leading_dot_still_blocks_budget_edits():
    manifest = load_perf_manifest({'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake']}],
                                   'protected_paths': ['./perf/*']})
    events = [{'seq': 1, 'kind': 'agent.start', 'name': 'agent', 'payload': {}},
              {'seq': 2, 'kind': 'file.edit', 'name': 'apply_patch',
               'payload': {'diff': '*** Update File: perf/budgets.json\n+ "brake": 9\n'}}]
    report = check_session({'id': 't', 'events': events}, manifest)
    assert any(f['rule'] == 'PERF-004' and f['severity'] == 'blocker' for f in report['findings'])


def test_empty_and_missing_patterns_match_nothing():
    assert not matches('src/a.c', [])
    assert not matches('src/a.c', None)
    assert not matches('src/a.c', ['', './', '/'])
