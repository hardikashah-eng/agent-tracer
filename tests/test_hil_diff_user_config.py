"""The HIL diff must not change shape with the user's git config.

snapshot() feeds parse_diff() (keys files on the b/ path, which decides the perf task and score)
and patcher.verify() (replays the diff with ``git apply``, which strips one path component).
diff.noprefix and diff.mnemonicPrefix in the user's or repo's git config used to reshape it.
"""
import json
import subprocess

import pytest

from backend.hil import core
from backend.hil.config import load_project
from backend.hil.patcher import verify
from backend.hil.workspace import snapshot
from backend.safety.extract import parse_diff

BASE = 'float compute_torque(float requested)\n{\n    float out = requested;\n    return out;\n}\n'
MANIFEST = {'tasks': [{'name': 'brake_10ms', 'paths': ['src/brake'], 'scenarios': ['b1', 'b2'],
                       'budgets': {'latency_p99_ms': 8.0}}],
            'smoke_scenarios': ['smoke'], 'target_hardware': ['orin-x*'], 'protected_paths': ['perf/*']}
PROFILE = {'tasks': {'brake_10ms': {'metrics': {'latency_p99_ms': 7.0}, 'functions': {'compute_torque': 0.31}}}}
PATH = 'src/brake/torque.c'


def git(root, *args):
    subprocess.run(['git', *args], cwd=root, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path):
    (tmp_path / 'src/brake').mkdir(parents=True)
    (tmp_path / 'perf').mkdir()
    (tmp_path / PATH).write_text(BASE)
    (tmp_path / 'perf/manifest.json').write_text(json.dumps(MANIFEST))
    (tmp_path / 'perf/profile.json').write_text(json.dumps(PROFILE))
    (tmp_path / '.gitignore').write_text('.hil/\n')
    (tmp_path / '.hil.json').write_text(json.dumps({
        'perf_manifest': 'perf/manifest.json', 'profile': 'perf/profile.json', 'base_ref': 'main',
        'runner': {'type': 'mock'}}))
    git(tmp_path, 'init', '-q', '-b', 'main')
    git(tmp_path, 'config', 'user.email', 't@t')
    git(tmp_path, 'config', 'user.name', 't')
    git(tmp_path, 'add', '-A')
    git(tmp_path, 'commit', '-qm', 'init')
    p = tmp_path / PATH
    p.write_text(p.read_text().replace('    float out = requested;\n',
                                       '    float out = requested;\n    float *buf = malloc(64);\n'))
    return tmp_path


# Set inside the temp repo's own config, the way a developer's ~/.gitconfig would apply.
USER_CONFIGS = [
    {'diff.noprefix': 'true'},
    {'diff.mnemonicPrefix': 'true'},
    {'color.ui': 'always', 'color.diff': 'always'},
]


@pytest.mark.parametrize('config', USER_CONFIGS, ids=lambda c: ','.join(c))
def test_snapshot_diff_has_plain_a_b_headers(repo, config):
    for key, value in config.items():
        git(repo, 'config', key, value)
    diff = snapshot(repo, 'main')['diff']
    assert f'--- a/{PATH}' in diff.splitlines()
    assert f'+++ b/{PATH}' in diff.splitlines()
    assert '\x1b[' not in diff
    assert list(parse_diff(diff)) == [PATH]


def test_impact_score_is_the_same_under_mnemonic_prefix(repo):
    plain = core.check(load_project(repo))
    git(repo, 'config', 'diff.mnemonicPrefix', 'true')
    mnemonic = core.check(load_project(repo))
    assert mnemonic['impact'] == plain['impact']
    assert mnemonic['plan'] == plain['plan']


def test_verify_replays_the_change_under_noprefix(repo):
    git(repo, 'config', 'diff.noprefix', 'true')
    project = load_project(repo)
    before = core.check(project)['impact']['score']
    patch = (f'--- a/{PATH}\n+++ b/{PATH}\n@@ -2,5 +2,4 @@\n {{\n     float out = requested;\n'
             '-    float *buf = malloc(64);\n     return out;\n }\n')
    # On main this raised HilError('Could not reproduce the current change in a worktree'):
    # git apply stripped 'src/' from the unprefixed paths.
    checks = verify(project, patch, before, project.path('perf/manifest.json'),
                    project.path('perf/profile.json'), None)
    assert checks['applies'] is True
    assert checks['score_after'] is not None
