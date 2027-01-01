"""enclosing_functions credits an added line to the function it was added to, not to an earlier copy of it."""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.config import load_project
from backend.perf.suggest import suggest_for_diff

SOURCE = ('void configure(void)\n{\n    std::lock_guard<std::mutex> g(m);\n    setup();\n}\n\n'
          'float cycle(float x)\n{\n    float out = x;\n    return out;\n}\n')
LOCK = '    std::lock_guard<std::mutex> g(m);'
MANIFEST = {'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {'lat': 8.0}}],
            'smoke_scenarios': ['smoke']}
PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.0}, 'functions': {'cycle': 0.4, 'configure': 0.01}}}}


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def project(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / 'src/brake/torque.c').write_text(SOURCE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    (tmp_path / '.hil.json').write_text(json.dumps({'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json',
                                                    'base_ref': 'main', 'runner': {'type': 'mock'}}))
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    # The agent adds the same lock line that configure() already has, inside the hot cycle() function.
    path = tmp_path / 'src/brake/torque.c'
    path.write_text(SOURCE.replace('    float out = x;\n', f'    float out = x;\n{LOCK}\n'))
    return load_project(tmp_path)


def test_added_line_is_credited_to_its_own_function(project):
    diff = core.check(project)['diff']
    assert core.enclosing_functions(project, diff) == {'src/brake/torque.c': {'cycle'}}


def test_profile_diff_targets_the_changed_hot_function(project):
    diff = core.check(project)['diff']
    manifest, profile, calibration = core._inputs(project)
    result = suggest_for_diff(diff, manifest, profile, calibration, [{'function': 'cycle', 'delta_pct': 12.0}],
                              core.enclosing_functions(project, diff))
    lock = next(s for s in result['suggestions'] if s['pattern'] == 'lock')
    assert lock['targeted'] and lock['target_reason'] == 'HIL profile: cycle +12.0%'
    assert lock['hotness'] == pytest.approx(0.4)


def test_unnumbered_patch_falls_back_to_the_first_matching_line(project):
    patch = f'*** Begin Patch\n*** Update File: src/brake/torque.c\n@@\n     float out = x;\n+{LOCK}\n*** End Patch\n'
    assert core.enclosing_functions(project, patch) == {'src/brake/torque.c': {'configure'}}


def test_stale_line_number_falls_back_to_text_search(project):
    diff = core.check(project)['diff']
    path = project.root / 'src/brake/torque.c'
    path.write_text('// header\n// moved\n' + path.read_text())  # the file changed after the diff was taken
    # The recorded line number now points at another line, so the first identical line in the file is used.
    assert core.enclosing_functions(project, diff) == {'src/brake/torque.c': {'configure'}}


def test_added_lines_counts_hunk_positions():
    diff = ('diff --git a/a.c b/a.c\n--- a/a.c\n+++ b/a.c\n@@ -1,3 +1,4 @@ int f(void)\n int f(void)\n'
            '--- removed line that looks like a header\n+++ added line that looks like a header\n+second\n'
            ' }\n\\ No newline at end of file\n@@ -10 +11,2 @@\n x\n+tail\n'
            '--- a/gone.c\n+++ /dev/null\n@@ -1 +0,0 @@\n-int gone;\n')
    assert core._added_lines(diff) == {'a.c': [(2, '++ added line that looks like a header'), (3, 'second'), (12, 'tail')]}
