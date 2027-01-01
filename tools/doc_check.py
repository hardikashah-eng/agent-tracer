"""Run the shell commands in a Markdown doc and check what they print and how they exit.

    python tools/doc_check.py docs/SAFETY_HIL_WALKTHROUGH.md [--workdir DIR] [--list]

Only fenced ``bash`` or ``sh`` blocks with a marker comment on the line directly
above the opening fence are run; every other block is left alone:

    <!-- doc-check: exit=1 expect="verdict fail" expect="brake_test_tampering" -->
    ```bash
    python -m backend.safety ...
    ```

Options in the marker:
  exit=N        expected exit status of the block (default 0)
  expect="..."  text that must appear in the block's stdout or stderr (repeatable)

Each block runs as one ``bash -e -o pipefail`` script, in order, in the same
working directory, so files written by one block are there for the next, the way
a reader's terminal would be. Environment variables do not carry over between
blocks. The repository root is put on PYTHONPATH, ``python`` and ``python3``
point at the interpreter running this tool, user and system git config is
ignored, and AGENT_TRACER_*, AGENT_SAFETY_* and AGENT_HIL_* variables from the
caller are dropped, so a run does not depend on the machine it runs on. Relative
links in the doc are checked too.

Without --workdir the run uses a new temporary directory and removes it after.
Exit codes: 0 every block and link checked out, 1 something did not, 2 bad doc or bash missing.
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MARKER = re.compile(r'^\s*<!--\s*doc-check:?(?P<opts>.*?)-->\s*$')
FENCE = re.compile(r'^(?P<indent>\s*)(?P<ticks>`{3,}|~{3,})\s*(?P<info>[\w+-]*)')
SHELLS = {'bash', 'sh'}
DROPPED_ENV = ('AGENT_TRACER_', 'AGENT_SAFETY_', 'AGENT_HIL_')
LINK = re.compile(r'\[[^\]]*\]\((?P<target>[^)\s]+)\)')


class DocError(ValueError):
    """The doc's markers or fences are malformed."""


@dataclass
class Block:
    line: int                      # 1-based line of the opening fence
    script: str
    exit: int = 0
    expect: list[str] = field(default_factory=list)


def _options(raw: str, line: int) -> tuple[int, list[str]]:
    try:
        tokens = shlex.split(raw)
    except ValueError as exc:
        raise DocError(f'line {line}: cannot read doc-check options: {exc}') from exc
    code, expect = 0, []
    for token in tokens:
        key, sep, value = token.partition('=')
        if key == 'exit' and sep and value.lstrip('-').isdigit():
            code = int(value)
        elif key == 'expect' and sep and value:
            expect.append(value)
        else:
            raise DocError(f'line {line}: unknown doc-check option {token!r} (use exit=N or expect="text")')
    return code, expect


def parse_blocks(markdown: str) -> list[Block]:
    """Marked shell blocks in document order. Raises DocError on a marker that does not sit on a shell fence."""
    lines = markdown.splitlines()
    blocks, i = [], 0
    while i < len(lines):
        marker = MARKER.match(lines[i])
        if not marker:
            i += 1
            continue
        fence = FENCE.match(lines[i + 1]) if i + 1 < len(lines) else None
        if not fence:
            raise DocError(f'line {i + 1}: a doc-check marker must sit directly above a ```bash fence')
        if fence.group('info') not in SHELLS:
            raise DocError(f'line {i + 2}: doc-check runs bash or sh blocks only, not {fence.group("info") or "untagged"!r}')
        code, expect = _options(marker.group('opts'), i + 1)
        ticks, indent = fence.group('ticks'), fence.group('indent')
        body, j = [], i + 2
        while j < len(lines) and not lines[j].strip().startswith(ticks):
            body.append(lines[j][len(indent):] if lines[j].startswith(indent) else lines[j])
            j += 1
        if j >= len(lines):
            raise DocError(f'line {i + 2}: code block is never closed')
        blocks.append(Block(line=i + 2, script='\n'.join(body) + '\n', exit=code, expect=expect))
        i = j + 1
    return blocks


def broken_links(markdown: str, base: Path) -> list[str]:
    """Relative link targets in the doc that do not exist on disk (web links and anchors are not checked)."""
    missing = []
    in_fence = False
    for line in markdown.splitlines():
        if FENCE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        for m in LINK.finditer(line):
            target = m.group('target').split('#', 1)[0]
            if not target or re.match(r'^[a-z][a-z0-9+.-]*:', target, re.I):
                continue
            if not (base / target).exists():
                missing.append(m.group('target'))
    return missing


def _env(shim_dir: Path) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith(DROPPED_ENV)}
    env['PYTHONPATH'] = os.pathsep.join(p for p in (str(ROOT), env.get('PYTHONPATH', '')) if p)
    env['PATH'] = os.pathsep.join((str(shim_dir), env.get('PATH', '')))
    env['GIT_CONFIG_GLOBAL'] = os.devnull
    env['GIT_CONFIG_NOSYSTEM'] = '1'
    env['PYTHONDONTWRITEBYTECODE'] = '1'
    return env


def _shims(directory: Path) -> Path:
    shim_dir = directory / '.doc-check-bin'
    shim_dir.mkdir(exist_ok=True)
    for name in ('python', 'python3'):
        shim = shim_dir / name
        shim.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding='utf-8')
        shim.chmod(0o755)
    return shim_dir


def _text(data) -> str:
    return data.decode('utf-8', 'replace') if isinstance(data, bytes) else (data or '')


def run_blocks(blocks: list[Block], workdir: Path, timeout: float = 120.0, bash: str | None = None) -> list[dict]:
    """Run each block in workdir; one result per block with ok, exit, expected_exit, missing and output."""
    bash = bash or shutil.which('bash')
    if not bash:
        raise DocError('bash is needed to run doc commands')
    workdir.mkdir(parents=True, exist_ok=True)
    env = _env(_shims(workdir))
    results = []
    for block in blocks:
        try:
            proc = subprocess.run([bash, '-e', '-o', 'pipefail', '-c', block.script], cwd=workdir, env=env,
                                  capture_output=True, text=True, timeout=timeout)
            code, output = proc.returncode, proc.stdout + proc.stderr
        except subprocess.TimeoutExpired as exc:
            code, output = None, f'timed out after {timeout:g}s\n' + _text(exc.stdout) + _text(exc.stderr)
        missing = [text for text in block.expect if text not in output]
        results.append({'line': block.line, 'exit': code, 'expected_exit': block.exit, 'missing': missing,
                        'output': output, 'ok': code == block.exit and not missing})
    return results


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog='python tools/doc_check.py', description=__doc__.splitlines()[0])
    parser.add_argument('docs', nargs='+', help='Markdown files to check')
    parser.add_argument('--workdir', help='Run here and keep the files (default: a temporary directory, removed after)')
    parser.add_argument('--list', action='store_true', help='Only list the marked blocks')
    parser.add_argument('--timeout', type=float, default=120.0, help='Seconds per block (default 120)')
    args = parser.parse_args(argv)
    failed = False
    for doc in args.docs:
        path = Path(doc)
        try:
            text = path.read_text(encoding='utf-8')
            blocks = parse_blocks(text)
        except (OSError, DocError) as exc:
            print(f'error: {doc}: {exc}', file=sys.stderr)
            return 2
        if args.list:
            for b in blocks:
                print(f'{doc}:{b.line} exit={b.exit} expect={b.expect}\n{b.script}')
            continue
        for target in broken_links(text, path.parent):
            failed = True
            print(f'FAIL {doc}: broken link {target}')
        workdir = Path(args.workdir) if args.workdir else Path(tempfile.mkdtemp(prefix='doc-check-'))
        try:
            results = run_blocks(blocks, workdir / path.stem if len(args.docs) > 1 else workdir, args.timeout)
        except DocError as exc:
            print(f'error: {exc}', file=sys.stderr)
            return 2
        finally:
            if not args.workdir:
                shutil.rmtree(workdir, ignore_errors=True)
        for r in results:
            if r['ok']:
                print(f'ok   {doc}:{r["line"]} exit {r["exit"]}')
                continue
            failed = True
            why = []
            if r['exit'] != r['expected_exit']:
                why.append(f'exit {r["exit"]}, expected {r["expected_exit"]}')
            if r['missing']:
                why.append('missing ' + ', '.join(repr(m) for m in r['missing']))
            print(f'FAIL {doc}:{r["line"]} ' + '; '.join(why))
            print('  ' + r['output'].rstrip().replace('\n', '\n  ')[-4000:])
        print(f'{doc}: {sum(r["ok"] for r in results)}/{len(results)} blocks passed')
    return 1 if failed else 0


if __name__ == '__main__':
    raise SystemExit(main())
