"""LLM patch verification re-scores the patched change on the same terms as the suggestion it answers.

Before the fix, ``patcher.verify`` compared the whole change's maximum score, computed without the enclosing
functions, against one task's ``score_before``, which the suggestion engine computed with them. A comment-only
patch then looked like it lowered the predicted impact, and a patch that removed a lower-scored task's flag
looked like it raised it.
"""
import json
import subprocess

import pytest

from backend.advisor.judge import CallableJudge
from backend.hil import core
from backend.hil.config import load_project
from backend.hil import patcher
from backend.perf.suggest import suggest_for_diff

BRAKE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
PERCEP = 'void preprocess(Frame& f)\n{\n    int n = f.size;\n    return;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {'lat': 8.0}},
                      {'name': 'percep', 'paths': ['src/percep'], 'scenarios': ['p1'], 'budgets': {'lat': 30.0}}],
            'smoke_scenarios': ['smoke']}
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.0}, 'functions': {'compute_torque': 0.4}},
                     'percep': {'metrics': {'lat': 25.0}, 'functions': {'preprocess': 0.2}}}}

# Comment-only: changes nothing the predictor looks at.
NOOP_BRAKE = ('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n@@ -4,3 +4,4 @@\n'
              '     float* buf = new float[64];\n     return out;\n }\n+// tuned\n')
# Removes the percep task's only flagged line.
FIX_PERCEP = ('--- a/src/percep/pre.cu\n+++ b/src/percep/pre.cu\n@@ -1,6 +1,5 @@\n void preprocess(Frame& f)\n {\n'
              '     int n = f.size;\n-    printf("n=%d", n);\n     return;\n }\n')


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def project(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'src/percep').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(BRAKE)
    (tmp_path / 'src/percep/pre.cu').write_text(PERCEP)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    (tmp_path / '.hil.json').write_text(json.dumps({'perf_manifest': 'perf/manifest.json',
                                                    'profile': 'perf/profile.json', 'base_ref': 'main'}))
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    # The agent's uncommitted change: two flags in brake (high score), one in percep (lower score).
    (tmp_path / 'src/brake/torque.c').write_text(BRAKE.replace(
        'requested;\n', 'requested;\n    cudaMemcpy(h, d, n, cudaMemcpyDeviceToHost);\n    float* buf = new float[64];\n', 1))
    (tmp_path / 'src/percep/pre.cu').write_text(PERCEP.replace('f.size;\n', 'f.size;\n    printf("n=%d", n);\n', 1))
    return load_project(tmp_path)


def _suggestions(project):
    diff = core.check(project)['diff']
    result = suggest_for_diff(diff, MANIFEST, PROFILE, None, [], core.enclosing_functions(project, diff))
    return {s['task']: s for s in result['suggestions']}


def test_comment_only_patch_does_not_lower_the_score(project):
    brake = _suggestions(project)['brake']
    checks = patcher.verify(project, NOOP_BRAKE, brake['score_before'], MANIFEST, PROFILE, None, task='brake')
    assert checks['applies']
    assert checks['score_after'] == brake['score_before']
    assert not checks['lower']


def test_patch_that_clears_a_lower_scored_task_counts_as_lower(project):
    suggestions = _suggestions(project)
    percep = suggestions['percep']
    assert percep['score_before'] < suggestions['brake']['score_before']
    checks = patcher.verify(project, FIX_PERCEP, percep['score_before'], MANIFEST, PROFILE, None, task='percep')
    assert checks['applies'] and checks['score_after'] == 0.0 and checks['lower']


def test_suggest_keeps_the_real_fix_and_drops_the_comment_only_patch(project):
    reply = json.dumps({'patches': [{'remedy': 'async_pinned', 'explanation': 'noop', 'diff': NOOP_BRAKE},
                                    {'remedy': 'preallocate_init', 'explanation': 'noop', 'diff': NOOP_BRAKE},
                                    {'remedy': 'trace_ring', 'explanation': 'drop the printf', 'diff': FIX_PERCEP}]})
    out = core.suggest(project, llm=True, client=CallableJudge(lambda p: reply), top=3, max_patches=3)
    by_task = {}
    for s in out['suggestions']:
        by_task.setdefault(s['task'], []).extend(s.get('patches', []))
    assert by_task['brake'] == []
    assert [p['remedy'] for p in by_task['percep']] == ['trace_ring'] and by_task['percep'][0]['score_after'] == 0.0
    assert out['llm_patches_dropped'] == 2


def test_task_score_falls_back_to_whole_change():
    impact = {'score': 0.8, 'tasks': [{'task': 'a', 'score': 0.8}, {'task': 'b', 'score': 0.3}]}
    assert patcher.task_score(impact, None) == 0.8
    assert patcher.task_score(impact, 'b') == 0.3
    assert patcher.task_score(impact, 'gone') == 0.0
