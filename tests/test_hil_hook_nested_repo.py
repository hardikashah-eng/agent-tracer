"""The HIL hooks must agree with load_project on which project a cwd belongs to.

load_project/find_root stop at the nearest directory holding .hil.json or .git.
A nested repository (submodule, vendored checkout or git worktree, where .git
may be a file) under a HIL project is therefore its own, unconfigured project,
and its pushes and finishes must not be blocked with "HIL gate could not run".
"""
import json
import subprocess

import pytest

from backend.hil.hook import run as hook

PUSH = {'tool_name': 'Bash', 'tool_input': {'command': 'git push origin HEAD'}}


def _hil_project(root, cfg=None):
    root.mkdir(parents=True, exist_ok=True)
    (root / '.git').mkdir()
    (root / '.hil.json').write_text(json.dumps(cfg if cfg is not None else {'perf_manifest': 'perf/manifest.json'}))
    return root


@pytest.mark.parametrize('git_marker', ['dir', 'file', 'init'])
def test_nested_repo_under_hil_project_is_not_blocked(tmp_path, git_marker):
    outer = _hil_project(tmp_path / 'outer')
    nested = outer / 'vendor' / 'lib'
    nested.mkdir(parents=True)
    if git_marker == 'dir':
        (nested / '.git').mkdir()
    elif git_marker == 'file':  # submodules and worktrees carry a .git file
        (nested / '.git').write_text('gitdir: ../../.git/modules/lib\n')
    else:
        subprocess.run(['git', 'init', '-q', str(nested)], check=True, capture_output=True)

    assert hook('pretool', {'cwd': str(nested), **PUSH}) == (0, '')
    assert hook('stop', {'cwd': str(nested)}) == (0, '')
    assert hook('pretool', {'cwd': str(nested / 'sub'), **PUSH}) == (0, '')


def test_subdirectory_of_hil_project_is_still_gated(tmp_path):
    # No nested .git: the subdirectory belongs to the HIL project, so the hook
    # must still run the gate (here it fails on the broken config, as before).
    outer = _hil_project(tmp_path / 'outer', cfg={})
    sub = outer / 'src' / 'brake'
    sub.mkdir(parents=True)
    code, message = hook('pretool', {'cwd': str(sub), **PUSH})
    assert code == 2
    assert 'perf_manifest' in message


def test_nested_repo_with_its_own_config_is_gated(tmp_path):
    outer = _hil_project(tmp_path / 'outer')
    nested = _hil_project(outer / 'vendor' / 'lib', cfg={})
    code, message = hook('pretool', {'cwd': str(nested), **PUSH})
    assert code == 2
    assert 'perf_manifest' in message
