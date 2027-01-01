"""The HIL pre-tool gate sees `git push` behind git's own options.

On main the gate matched only the literal ``git push``. ``git -C repo push``, ``git -c k=v push``,
``git --git-dir=... push`` and ``git --no-pager push`` all push, but went through unblocked while
the change still needed HIL, although the docs say pushing "stays blocked; there is no limit".
"""
import pytest

from backend.hil.hook import _wants_push
from backend.hil.hook import run as hook
from tests.test_hil import change, repo  # noqa: F401 - repo is a fixture

PUSHES = [
    'git -C /work/app push origin feature',
    'cd app && git -C . push -u origin HEAD',
    'git -C "/home/me/my repo" push',
    "git -c credential.helper= push origin HEAD",
    'git -c user.name="A B" -C sub push',
    'git --git-dir=/w/.git --work-tree=/w push',
    'git --work-tree /srv/app push',
    'git --no-pager push --force-with-lease',
    'git -P push',
    '/usr/bin/git -C repo push',
]
NOT_PUSHES = [
    'git status',
    'git -C /work/app status',
    'git -C /work/app pull --rebase',
    'git -C push status',          # "push" is the -C directory here
    'git log -C push',             # "push" is a log argument
    'git -C repo status && echo push',
    'git --no-pager log --oneline -5',
]


def _bash(command):
    return {'tool_name': 'Bash', 'tool_input': {'command': command}}


@pytest.mark.parametrize('command', PUSHES)
def test_push_behind_git_options_is_seen(command):
    assert _wants_push(_bash(command))


@pytest.mark.parametrize('command', NOT_PUSHES)
def test_other_git_commands_are_not_pushes(command):
    assert not _wants_push(_bash(command))


def test_plain_push_and_pr_commands_still_match():
    assert _wants_push(_bash('git push origin feature'))
    assert _wants_push(_bash('gh pr create --fill'))


def test_hook_blocks_git_dash_c_push_until_hil_clears(repo):  # noqa: F811
    change(repo, 'v.push_back(out);')
    event = {'cwd': str(repo), **_bash(f'git -C {repo} push origin feature')}
    code, message = hook('pretool', event)
    assert code == 2 and 'push blocked' in message
