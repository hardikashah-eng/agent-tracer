"""Optional LLM patch writer for HIL-impact suggestions, with verification before anything is shown.

The model (configured like the advisor's judge: AGENT_TRACER_JUDGE=openai|anthropic,
AGENT_TRACER_JUDGE_MODEL, AGENT_TRACER_JUDGE_URL, AGENT_TRACER_JUDGE_API_KEY; an
on-prem vLLM endpoint works) proposes a unified diff that applies one remedy.
A proposal is kept only if, in a throwaway git worktree with the agent's change applied:

  1. the patch applies cleanly,
  2. the predictor scores the patched change lower than the current change, and
  3. the project's verify command (build + unit tests, from .hil.json "verify") passes.

Proposals that fail any check are dropped and only counted. Kept patches are
written to .hil/suggestions/ for the agent to review and `git apply`.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from ..advisor.judge import parse_json_object, redact
from ..perf.plan import score_diff
from ..perf.suggest import GUARDRAILS, PLAYBOOK
from .config import HilError, Project
from .workspace import snapshot

PROMPT = """You are a performance engineer for real-time automotive software running on {hardware}.
A code change was flagged for HIL impact. Write a minimal patch that applies ONE of the remedies below.

Task: {task} (predicted impact {score:.2f}; budget headroom {headroom}; changed function's share of task time {hotness})
Flag: {title} at {path}: `{line}`

Remedies (choose one, by id):
{remedies}

Rules you must follow:
{guardrails}
- Change only {path}. Keep behaviour and outputs identical. Keep the patch small.

Current content of {path} (with the agent's change):
```
{content}
```

Answer ONLY with JSON: {{"patches": [{{"remedy": "<remedy id>", "explanation": "<max 40 words>",
"diff": "<unified diff of {path} with ---/+++ a/ b/ headers and @@ hunks>"}}]}} with at most {n} patches."""


def _run(cmd, cwd, timeout=600, env=None, shell=False):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env, shell=shell)


_HUNK = re.compile(r'^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@')


def _header_path(rest: str) -> str:
    """The path of a ---/+++ header, without the trailing tab and timestamp that plain `diff -u` adds."""
    return rest.split('\t', 1)[0]


def _prefixed(path: str, prefix: str) -> str:
    if path == '/dev/null':
        return path
    if path.startswith('"'):
        return '"' + prefix + path[1:]
    return prefix + path


def with_git_prefixes(diff: str) -> str:
    """Give a unified diff git's ``a/``/``b/`` path prefixes when the model wrote it without them.

    ``git apply`` strips one leading path component (``-p1``), so ``--- src/x.c`` would be read as ``x.c`` and a
    correct patch would fail to apply. A diff whose headers already carry ``a/`` or ``b/`` is returned unchanged,
    and so is anything that is not a diff. Only file headers are rewritten: hunk lines that happen to start
    with ``---`` or ``+++`` are counted out from the ``@@`` line counts and left alone.
    """
    lines = diff.split('\n')
    headers = []  # (index, kind) of the ---, +++ and `diff --git` lines outside hunks
    old = new = 0
    for i, line in enumerate(lines):
        if old > 0 or new > 0:
            if line.startswith('-'):
                old -= 1
            elif line.startswith('+'):
                new -= 1
            elif not line.startswith('\\'):
                old -= 1
                new -= 1
            continue
        m = _HUNK.match(line)
        if m:
            old = int(m.group(1)) if m.group(1) is not None else 1
            new = int(m.group(2)) if m.group(2) is not None else 1
        elif line.startswith('--- ') or line.startswith('+++ ') or line.startswith('diff --git '):
            headers.append((i, line[:4]))
    paths = [_header_path(lines[i][4:]).lstrip('"') for i, kind in headers if kind in ('--- ', '+++ ')]
    if not paths or any(p.startswith(('a/', 'b/')) for p in paths):
        return diff
    for i, kind in headers:
        line = lines[i]
        if kind == 'diff':
            names = line[len('diff --git '):]
            half = len(names) // 2
            if len(names) % 2 == 1 and names[half] == ' ' and names[:half] == names[half + 1:]:
                lines[i] = f'diff --git a/{names[:half]} b/{names[:half]}'
            continue
        path, sep, stamp = line[4:].partition('\t')
        lines[i] = kind + _prefixed(path, 'a/' if kind == '--- ' else 'b/') + sep + stamp
    return '\n'.join(lines)


def propose(client, suggestion: dict, content: str, n: int = 2, hardware: str = 'the target') -> list[dict]:
    remedies = '\n'.join(f"- {r['id']}: {r['how']} (trade-off: {r['tradeoff']})" for r in suggestion['remedies'])
    lines = content.splitlines()
    if len(lines) > 400:
        content = '\n'.join(lines[:400]) + '\n... (truncated)'
    prompt = PROMPT.format(hardware=hardware, task=suggestion['task'], score=suggestion['score_before'],
                           headroom='unknown' if suggestion['headroom'] is None else f"{suggestion['headroom']:.0%}",
                           hotness='unknown' if suggestion['hotness'] is None else f"{suggestion['hotness']:.0%}",
                           title=suggestion['title'], path=suggestion['path'], line=suggestion['line'],
                           remedies=remedies, guardrails='\n'.join(f'- {g}' for g in GUARDRAILS),
                           content=redact(content), n=n)
    try:
        reply = parse_json_object(client.complete(prompt))
    except Exception:  # noqa: BLE001 - a bad model reply means no proposals, not a crash
        return []
    valid_ids = {r.id for r in PLAYBOOK.get(suggestion['pattern'], ())}
    out = []
    for p in (reply.get('patches') or [])[:n]:
        if isinstance(p, dict) and isinstance(p.get('diff'), str) and p.get('remedy') in valid_ids:
            out.append({'remedy': p['remedy'], 'explanation': str(p.get('explanation', ''))[:300],
                        'diff': with_git_prefixes(p['diff'])})
    return out


def verify(project: Project, patch: str, score_before: float, manifest, profile, calibration) -> dict:
    """Apply the agent's change and the patch in a throwaway worktree, then re-score and run the verify command."""
    root = project.root
    checks = {'applies': False, 'score_before': score_before, 'score_after': None, 'lower': False,
              'verify': {'ran': False, 'ok': None, 'tail': ''}}
    current = snapshot(root, 'HEAD')['diff']
    tmp = Path(tempfile.mkdtemp(prefix='hil-verify-'))
    wt = tmp / 'wt'
    try:
        res = _run(['git', 'worktree', 'add', '--detach', '-q', str(wt), 'HEAD'], root)
        if res.returncode != 0:
            raise HilError(f'git worktree add failed: {res.stderr.strip()}', 2)
        for name, text in (('current.diff', current), ('candidate.diff', patch)):
            (tmp / name).write_text(text if text.endswith('\n') else text + '\n', encoding='utf-8')
        if current.strip() and _run(['git', 'apply', '--whitespace=nowarn', str(tmp / 'current.diff')], wt).returncode != 0:
            raise HilError('Could not reproduce the current change in a worktree', 2)
        if _run(['git', 'apply', '--check', '--whitespace=nowarn', str(tmp / 'candidate.diff')], wt).returncode != 0:
            return checks
        _run(['git', 'apply', '--whitespace=nowarn', str(tmp / 'candidate.diff')], wt)
        checks['applies'] = True
        after = score_diff(snapshot(wt, project.config['base_ref'])['diff'], manifest, profile, calibration)
        checks['score_after'] = after['impact']['score']
        checks['lower'] = checks['score_after'] < score_before
        cmd = (project.config.get('verify') or {}).get('command')
        if cmd and checks['lower']:
            proc = _run(cmd, wt, timeout=(project.config.get('verify') or {}).get('timeout_seconds', 1800),
                        env={**os.environ, 'HIL_VERIFY': '1'}, shell=True)
            checks['verify'] = {'ran': True, 'ok': proc.returncode == 0,
                                'tail': '\n'.join((proc.stdout + proc.stderr).strip().splitlines()[-10:])}
        return checks
    finally:
        _run(['git', 'worktree', 'remove', '--force', str(wt)], root)
        shutil.rmtree(tmp, ignore_errors=True)


def verified(checks: dict, require_verify_command: bool) -> bool:
    if not (checks['applies'] and checks['lower']):
        return False
    if checks['verify']['ran']:
        return bool(checks['verify']['ok'])
    return not require_verify_command


def write_patches(project: Project, suggestion_id: str, patches: list[dict]) -> list[str]:
    d = project.state_dir / 'suggestions'
    d.mkdir(parents=True, exist_ok=True)
    paths = []
    safe = suggestion_id.replace('/', '_').replace(':', '_')
    for i, p in enumerate(patches, 1):
        path = d / f'{safe}-{p["remedy"]}-{i}.diff'
        path.write_text(p['diff'] if p['diff'].endswith('\n') else p['diff'] + '\n', encoding='utf-8')
        (path.with_suffix('.json')).write_text(json.dumps({k: v for k, v in p.items() if k != 'diff'}, indent=2),
                                              encoding='utf-8')
        paths.append(str(path.relative_to(project.root)))
    return paths
