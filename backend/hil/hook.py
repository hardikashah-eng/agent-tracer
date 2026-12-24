"""Claude Code hooks that keep HIL in the loop.

    stop     blocks the agent from finishing while the change needs HIL and has no passing result
    pretool  blocks `git push`, `gh pr create/merge` and PR-creating tools until HIL is cleared

Configure in the project's .claude/settings.json (adjust the agent-tracer path):

    {"hooks": {
      "Stop": [{"hooks": [{"type": "command", "command": "PYTHONPATH=/path/to/agent-tracer python3 -m backend.hil.hook stop"}]}],
      "PreToolUse": [{"matcher": "Bash|mcp__.*pull_request.*",
        "hooks": [{"type": "command", "command": "PYTHONPATH=/path/to/agent-tracer python3 -m backend.hil.hook pretool"}]}]}}

Exit code 2 blocks and returns the reason to the agent. Finishing is blocked at
most ``stop_block_limit`` times per build (default 2), so a farm outage cannot
trap the agent; pushing stays blocked until HIL clears the change. Projects
without .hil.json are never blocked.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from . import core
from .config import HilError, State, load_project

# Git's own options may stand between `git` and `push` (`git -C repo push`, `git -c k=v push`,
# `git --git-dir=... push`, `git --no-pager push`); the gate must see through them.
_ARG = r'''(?:"[^"]*"|'[^']*'|[^\s"';&|])+'''
_GIT_OPTION = (rf'(?:-[Cc]\s+{_ARG}|--(?:git-dir|work-tree|namespace|super-prefix|config-env|attr-source)(?:=|\s+){_ARG}'
               rf'|--[a-z][a-z-]*(?:={_ARG})?|-[pP])')
PUSH = re.compile(rf'(\bgit(?:\s+{_GIT_OPTION})*\s+push\b|\bgh\s+pr\s+(?:create|merge|ready)\b|\bgh\s+api\b[^\n]*\bpulls\b)')


def _wants_push(event: dict) -> bool:
    tool = str(event.get('tool_name') or '')
    if re.search(r'(pull_request|create_pr|merge_pr)', tool, re.I) and not re.search(r'(get|list|read|search)', tool, re.I):
        return True
    command = (event.get('tool_input') or {}).get('command')
    return isinstance(command, str) and bool(PUSH.search(command))


def run(mode: str, event: dict) -> tuple[int, str]:
    cwd = event.get('cwd')
    if not (Path(cwd or '.') / '.hil.json').exists() and not _has_config_above(cwd):
        return 0, ''
    if mode == 'pretool' and not _wants_push(event):
        return 0, ''
    try:
        project = load_project(cwd)
        status = core.gate(project)
    except HilError as exc:
        if mode == 'pretool':
            return 2, f'HIL gate could not run, push blocked: {exc}'
        return 0, f'HIL gate could not run: {exc}'
    if status['satisfied']:
        return 0, ''
    if mode == 'pretool':
        return 2, f"HIL gate: push blocked. {status['reason']}"
    state = State(project)
    data = state.load()
    blocks = data.setdefault('stop_blocks', {})
    count = blocks.get(status['build'], 0)
    limit = project.config.get('stop_block_limit', 2)
    if count >= limit:
        return 0, f"HIL gate: finishing allowed after {limit} reminders, but the change is NOT cleared. {status['reason']}"
    blocks[status['build']] = count + 1
    state.save(data)
    return 2, f"HIL gate: {status['reason']} Run it before finishing (use `--background` and keep working if it takes long)."


def _has_config_above(cwd) -> bool:
    start = Path(cwd or '.').resolve()
    return any((d / '.hil.json').exists() for d in [start, *start.parents])


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    mode = argv[0] if argv else ''
    if mode not in ('stop', 'pretool'):
        print('usage: python -m backend.hil.hook stop|pretool', file=sys.stderr)
        return 2
    try:
        event = json.load(sys.stdin)
    except ValueError:
        event = {}
    code, message = run(mode, event)
    if message:
        print(message, file=sys.stderr)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
