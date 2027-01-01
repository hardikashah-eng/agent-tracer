"""Read the change under test from git: the diff against the base and a content-addressed build id.

Both include uncommitted and untracked files, using a throwaway index, so the
agent does not have to commit before asking for HIL. The build id is the git
tree hash of the working tree: the same content always gets the same id, so
HIL results can be reused and matched to the code that was measured.
"""
from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from .config import HilError


# Pin everything in the diff's shape that the user's git config could change, so the output is always
# one plain unified diff with a/ and b/ prefixes: parse_diff() keys files on the b/ path, and verify()
# replays it with ``git apply`` (-p1). diff.noprefix, diff.mnemonicPrefix, diff.srcPrefix/dstPrefix,
# color.ui=always, diff.external and textconv drivers would otherwise reshape or replace it.
DIFF_FLAGS = ('--no-color', '--no-ext-diff', '--no-textconv', '--src-prefix=a/', '--dst-prefix=b/', '--unified=3')


def _git(root: Path, *args: str, env: dict | None = None) -> str:
    try:
        out = subprocess.run(['git', *args], cwd=root, env=env, check=True, capture_output=True, text=True)
    except FileNotFoundError as exc:
        raise HilError('git is not installed', 2) from exc
    except subprocess.CalledProcessError as exc:
        raise HilError(f"git {' '.join(args)} failed: {exc.stderr.strip()}", 2) from exc
    return out.stdout


def snapshot(root: Path, base_ref: str) -> dict:
    """{'build_id', 'diff', 'head', 'base'} for the working tree, untracked files included."""
    root = Path(root)
    _git(root, 'rev-parse', '--git-dir')
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, 'GIT_INDEX_FILE': str(Path(tmp) / 'index')}
        _git(root, 'read-tree', 'HEAD', env=env)
        _git(root, 'add', '-A', env=env)
        _git(root, 'rm', '-r', '-q', '--cached', '--ignore-unmatch', '.hil', env=env)  # loop state is not code
        tree = _git(root, 'write-tree', env=env).strip()
        try:
            base = _git(root, 'merge-base', base_ref, 'HEAD').strip()
        except HilError:
            base = _git(root, 'rev-parse', base_ref).strip()
        diff = _git(root, 'diff', '--cached', *DIFF_FLAGS, base, env=env)
    head = _git(root, 'rev-parse', 'HEAD').strip()
    return {'build_id': f'tree-{tree[:12]}', 'diff': diff, 'head': head, 'base': base}
