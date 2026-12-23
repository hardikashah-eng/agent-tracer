"""LLM patches written without git's ``a/``/``b/`` path prefixes are verified, not silently dropped.

Before the fix, ``patcher.verify`` ran ``git apply --check`` with git's default ``-p1``. A model that wrote
``--- src/brake/torque.c`` / ``+++ src/brake/torque.c`` (plain ``diff -u`` style, which many models do despite the
prompt) had one directory stripped from every path, so a correct patch was reported as "does not apply",
counted in ``llm_patches_dropped`` and never shown to the agent.
"""
import json

from backend.advisor.judge import CallableJudge
from backend.hil import core, patcher
from backend.hil.config import load_project
from tests.test_hil import change, repo, write_config  # noqa: F401  (fixture)

GOOD = 'ring[head] = out; head = (head + 1) % RING_LEN;'


def _body(old, new):
    return ('@@ -1,6 +1,6 @@\n float compute_torque(float requested)\n {\n'
            f'     float out = requested;\n-    {old}\n+    {new}\n     return out;\n }}\n')


def _setup(repo):
    write_config(repo, calibration=None, verify={'command': 'grep -q ring src/brake/torque.c'})
    change(repo, 'v.push_back(out);')
    return load_project(repo)


def _suggest(project, diff):
    reply = json.dumps({'patches': [{'remedy': 'ring_buffer', 'explanation': 'ring', 'diff': diff}]})
    return core.suggest(project, llm=True, client=CallableJudge(lambda p: reply), max_patches=1)


def test_unprefixed_patch_is_kept_and_saved_in_git_apply_form(repo):
    project = _setup(repo)
    diff = '--- src/brake/torque.c\n+++ src/brake/torque.c\n' + _body('v.push_back(out);', GOOD)
    out = _suggest(project, diff)
    patches = out['suggestions'][0]['patches']
    assert out['llm_patches_dropped'] == 0
    assert len(patches) == 1 and patches[0]['verify']['ok']
    saved = (repo / patches[0]['file']).read_text()
    # The saved file is what the agent runs `git apply` on, so it carries the prefixes git expects.
    assert saved.startswith('--- a/src/brake/torque.c\n+++ b/src/brake/torque.c\n')
    assert 'v.push_back(out);' in (repo / 'src/brake/torque.c').read_text()  # working tree untouched


def test_unprefixed_git_header_and_timestamps_are_normalised():
    diff = ('diff --git src/x.c src/x.c\nindex 1..2 100644\n--- src/x.c\t2026-12-01 10:00:00\n'
            '+++ src/x.c\t2026-12-01 10:05:00\n@@ -1 +1 @@\n--- old dashes\n+++ new pluses\n')
    out = patcher.with_git_prefixes(diff)
    assert out.splitlines()[:4] == ['diff --git a/src/x.c b/src/x.c', 'index 1..2 100644',
                                    '--- a/src/x.c\t2026-12-01 10:00:00', '+++ b/src/x.c\t2026-12-01 10:05:00']
    # Hunk lines that merely start with ---/+++ are content, not headers.
    assert out.splitlines()[-2:] == ['--- old dashes', '+++ new pluses']


def test_prefixed_and_new_file_patches_are_left_alone():
    prefixed = '--- a/src/x.c\n+++ b/src/x.c\n@@ -1 +1 @@\n-a\n+b\n'
    assert patcher.with_git_prefixes(prefixed) == prefixed
    new_file = '--- /dev/null\n+++ src/new.c\n@@ -0,0 +1 @@\n+int x;\n'
    assert patcher.with_git_prefixes(new_file) == '--- /dev/null\n+++ b/src/new.c\n@@ -0,0 +1 @@\n+int x;\n'
    already = '--- /dev/null\n+++ b/src/new.c\n@@ -0,0 +1 @@\n+int x;\n'
    assert patcher.with_git_prefixes(already) == already
    assert patcher.with_git_prefixes('not a diff') == 'not a diff'
