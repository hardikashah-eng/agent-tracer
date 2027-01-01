"""Claude Code PreToolUse hook: block edits to safety-related code without a valid requirement.

Configure in the project's .claude/settings.json (adjust the agent-tracer path):

    {"hooks": {"PreToolUse": [{"matcher": "Edit|Write|MultiEdit|NotebookEdit",
      "hooks": [{"type": "command", "command": "PYTHONPATH=/path/to/agent-tracer python3 -m backend.safety.hook"}]}]}}

Configuration (environment):
  AGENT_TRACER_SAFETY_MANIFEST  safety manifest JSON (required; without it the hook allows everything)
  AGENT_TRACER_REQUIREMENTS     requirements baseline JSON (optional; enables ID cross-checks)
  AGENT_SAFETY_REQUIREMENTS     requirement IDs for this session, comma or space separated
                                (alternatively a .agent-safety.json file {"requirements": [...]} in the project root)

Manifest paths are matched relative to the project root: CLAUDE_PROJECT_DIR when set, else the
nearest ancestor of the hook's cwd holding .agent-safety.json or .git, else the cwd. Relative
paths in the tool input are resolved against the cwd first.

Exit code 2 blocks the tool call and returns the reasons to the agent. If the
manifest or baseline is configured but cannot be read, the hook fails closed.
Other harnesses can call the same check through ``backend.safety.preflight``
or ``POST /api/safety/preflight``.
"""
from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

from .extract import parse_diff
from .manifest import load_manifest
from .preflight import preflight
from .requirements import load_baseline

PATH_KEYS = ('file_path', 'path', 'notebook_path', 'target_file')


def _paths(tool_input: dict) -> list[str]:
    paths = [tool_input[k] for k in PATH_KEYS if isinstance(tool_input.get(k), str)]
    for key in ('patch', 'diff', 'input'):
        if isinstance(tool_input.get(key), str):
            paths += list(parse_diff(tool_input[key]))
    return paths


def _project_root(cwd: Path, env) -> Path:
    """The directory the manifest's paths are relative to.

    The hook's ``cwd`` follows the agent's shell (``cd src`` moves it), so it is not the
    project root. Prefer Claude Code's CLAUDE_PROJECT_DIR, then the nearest ancestor of
    ``cwd`` holding .agent-safety.json or .git, then ``cwd`` itself.
    """
    if env.get('CLAUDE_PROJECT_DIR'):
        return Path(env['CLAUDE_PROJECT_DIR'])
    for candidate in (cwd, *cwd.parents):
        if (candidate / '.agent-safety.json').exists() or (candidate / '.git').exists():
            return candidate
    return cwd


def _relative(path: str, root: Path, cwd: Path | None = None) -> str:
    """Repository-relative path; a relative tool path is relative to the agent's cwd, not the root."""
    p = Path(path)
    if not p.is_absolute():
        if cwd is None:
            return p.as_posix()
        p = cwd / p
    try:
        return p.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return p.as_posix()


def _session_requirements(root: Path, env=os.environ) -> list[str]:
    raw = env.get('AGENT_SAFETY_REQUIREMENTS')
    if raw:
        return [r for r in re.split(r'[,\s]+', raw) if r]
    config = root / '.agent-safety.json'
    if config.exists():
        return [str(r) for r in json.loads(config.read_text(encoding='utf-8')).get('requirements', [])]
    return []


def run(event: dict, env=os.environ) -> tuple[int, str]:
    manifest_path = env.get('AGENT_TRACER_SAFETY_MANIFEST')
    if not manifest_path:
        return 0, ''
    cwd = Path(event.get('cwd') or env.get('CLAUDE_PROJECT_DIR') or os.getcwd())
    root = _project_root(cwd, env)
    try:
        manifest = load_manifest(manifest_path)
        baseline = load_baseline(env['AGENT_TRACER_REQUIREMENTS'], manifest.get('approved_statuses')) \
            if env.get('AGENT_TRACER_REQUIREMENTS') else None
        requirement_ids = _session_requirements(root, env)
    except (OSError, ValueError) as exc:
        return 2, f'Safety gate misconfigured, edit blocked: {exc}'
    reasons, warnings = [], []
    for path in _paths(event.get('tool_input') or {}):
        result = preflight(_relative(path, root, cwd), requirement_ids, manifest, baseline)
        reasons += result['reasons']
        warnings += result['warnings']
    if reasons:
        return 2, 'ISO 26262 safety gate blocked this edit:\n- ' + '\n- '.join(reasons) + \
            '\nSet the session requirement IDs (AGENT_SAFETY_REQUIREMENTS or .agent-safety.json) and retry.'
    return 0, '\n'.join(warnings)


def main() -> int:
    try:
        event = json.load(sys.stdin)
    except ValueError:
        print('Safety gate received invalid hook input; edit blocked.', file=sys.stderr)
        return 2
    code, message = run(event)
    if message:
        print(message, file=sys.stderr)
    return code


if __name__ == '__main__':
    raise SystemExit(main())
