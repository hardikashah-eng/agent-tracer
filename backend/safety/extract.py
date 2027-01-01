"""Turn captured tracer events into the facts the ISO 26262 rules need.

Facts are file edits, verification runs, human reviews and session context.
Explicit instrumentation (``file.edit``, ``verification.result``,
``review.completed`` events) is preferred. Without it, edits and verification
runs are inferred from tool calls and labelled ``inferred``.
"""
from __future__ import annotations

import difflib
import re
from dataclasses import dataclass, field
from typing import Any

from ..advisor.model import build_trace
from .manifest import classify_path

EDIT_TOOL = re.compile(r'(edit|write|patch|replace|create_file|insert|apply_diff|multiedit)', re.I)
READ_TOOL = re.compile(r'^(read|get|list|search|view|show|find|cat)', re.I)
SHELL_TOOL = re.compile(r'(bash|shell|terminal|exec|run_command|run_tests|^run$|command)', re.I)
PATH_KEYS = ('path', 'file_path', 'file', 'filename', 'target_file')
CONTENT_KEYS = ('content', 'file_text', 'text', 'contents')
DIFF_KEYS = ('diff', 'patch', 'input', 'unified_diff')

VERIFY_PATTERNS = (
    ('static_analysis', re.compile(r'\b(polyspace|axivion|cppcheck|clang-tidy|coverity|cov-analyze|misra|pc-?lint|'
                                   r'ldra|qac|helix|parasoft|codesonar|astree)\b', re.I)),
    ('coverage', re.compile(r'\b(gcovr?|lcov|llvm-cov|bullseye|vectorcast|testwell)\b', re.I)),
    ('unit_test', re.compile(r'\b(pytest|ctest|gtest|googletest|unittest|go test|cargo test|npm (?:run )?test|'
                             r'make (?:check|test)|bazel test|mvn test|gradle test|tox)\b', re.I)),
)


@dataclass
class Edit:
    seq: int
    path: str
    component: str | None
    asil: str
    is_test: bool
    added: list[str]
    removed: list[str] | None  # None when the tool overwrote the file and the old text is unknown
    requirement_ids: list[str]
    tool: str
    source: str  # 'explicit' or 'inferred'
    path_asil: str | None = None  # ASIL from the manifest path mapping, before requirement escalation


@dataclass
class Verification:
    seq: int
    type: str
    passed: bool
    tool: str
    qualified: bool | None
    coverage: dict
    command: str | None
    source: str
    requirements: list = field(default_factory=list)  # requirement IDs this run verifies

    @property
    def key(self) -> tuple:
        return (self.type, self.command or self.tool)


@dataclass
class Review:
    seq: int
    reviewer: str | None
    approved: bool


@dataclass
class Context:
    requirement_ids: list[str] = field(default_factory=list)
    initiator: str | None = None
    scope: list[str] | None = None
    model: str | None = None
    harness: str | None = None
    goal: str | None = None
    start_seq: int | None = None


@dataclass
class Facts:
    edits: list[Edit]
    verifications: list[Verification]
    reviews: list[Review]
    context: Context
    last_seq: int


def _as_list(value) -> list[str]:
    if value is None:
        return []
    if isinstance(value, (list, tuple, set)):
        return [str(v) for v in value if v not in (None, '')]
    return [str(value)]


def _line_delta(old: str, new: str) -> tuple[list[str], list[str]]:
    a, b = (old or '').splitlines(), (new or '').splitlines()
    added, removed = [], []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag in ('replace', 'delete'):
            removed.extend(a[i1:i2])
        if tag in ('replace', 'insert'):
            added.extend(b[j1:j2])
    return added, removed


HUNK_HEADER = re.compile(r'^@@ -\d+(?:,(\d+))? \+\d+(?:,(\d+))? @@')
PATCH_HEADER = re.compile(r'^\*\*\* (?:Update|Add|Delete) File: (.+)$')


def _diff_target(line: str) -> str | None:
    target = line[4:].split('\t')[0].strip()
    if target.startswith('b/'):  # git's default destination prefix
        target = target[2:]
    return None if target == '/dev/null' else target


def parse_diff(text: str) -> dict[str, tuple[list[str], list[str]]]:
    """Parse unified diffs and ``*** Update File:`` style patches into {path: (added, removed)}.

    Inside a unified-diff hunk the ``@@ -a,b +c,d @@`` line counts decide where the hunk ends, so a
    removed ``-- comment`` line (``--- comment``) or an added ``++ x`` line (``+++ x``) is content, not a
    file header. Inside a ``*** Update File:`` section only ``*** `` lines are headers.
    """
    files: dict[str, tuple[list[str], list[str]]] = {}
    current = None
    patch_mode = False  # inside a ``*** Update File:`` style section
    old_left = new_left = 0  # lines still owed by the current unified-diff hunk
    lines = (text or '').splitlines()
    for i, line in enumerate(lines):
        header = PATCH_HEADER.match(line)
        if header:
            current, patch_mode, old_left, new_left = header.group(1).strip(), True, 0, 0
            files.setdefault(current, ([], []))
            continue
        if old_left > 0 or new_left > 0:
            # A ``---``/``+++``/``@@`` triple that would leave this hunk unfinished means the counts were
            # too large (hand-written diff); read it as the next file's headers rather than swallow them.
            overcounted = (line.startswith('--- ') and i + 2 < len(lines) and lines[i + 1].startswith('+++ ')
                           and HUNK_HEADER.match(lines[i + 2]) and (old_left > 1 or new_left > 1))
            if line.startswith('\\'):  # "\ No newline at end of file"
                continue
            if not overcounted and (line == '' or line[0] in ' -+'):
                if line.startswith('-'):
                    old_left -= 1
                    if current is not None:
                        files[current][1].append(line[1:])
                elif line.startswith('+'):
                    new_left -= 1
                    if current is not None:
                        files[current][0].append(line[1:])
                else:
                    old_left, new_left = old_left - 1, new_left - 1
                continue
            old_left = new_left = 0  # malformed or short hunk: fall back to header handling below
        if patch_mode and (line.startswith('*** End Patch') or line.startswith('diff --git')):
            patch_mode, current = False, None
        if patch_mode:
            if line.startswith('*** ') or line.startswith('@@'):
                continue
        else:
            hunk = HUNK_HEADER.match(line)
            if hunk:
                old_left = int(hunk.group(1)) if hunk.group(1) is not None else 1
                new_left = int(hunk.group(2)) if hunk.group(2) is not None else 1
                continue
            if line.startswith('+++ '):
                current = _diff_target(line)
                if current:
                    files.setdefault(current, ([], []))
                continue
            if line.startswith('--- ') or line.startswith('diff --git') or line.startswith('@@'):
                continue
        if current is None:
            continue
        if line.startswith('+'):
            files[current][0].append(line[1:])
        elif line.startswith('-'):
            files[current][1].append(line[1:])
    return files


def _edits_from_arguments(args: dict) -> list[tuple[str, list[str], list[str] | None]]:
    out = []
    for key in DIFF_KEYS:
        value = args.get(key)
        if isinstance(value, str) and ('+++ ' in value or '*** ' in value):
            out.extend((p, a, r) for p, (a, r) in parse_diff(value).items())
    if out:
        return out
    path = next((args[k] for k in PATH_KEYS if isinstance(args.get(k), str)), None)
    if not path:
        return []
    if 'old_string' in args or 'new_string' in args or 'old_str' in args or 'new_str' in args:
        added, removed = _line_delta(args.get('old_string', args.get('old_str', '')),
                                     args.get('new_string', args.get('new_str', '')))
        return [(path, added, removed)]
    if isinstance(args.get('edits'), list):
        added, removed = [], []
        for item in args['edits']:
            if isinstance(item, dict):
                a, r = _line_delta(item.get('old_string', item.get('old_str', '')),
                                   item.get('new_string', item.get('new_str', '')))
                added += a
                removed += r
        return [(path, added, removed)]
    content = next((args[k] for k in CONTENT_KEYS if isinstance(args.get(k), str)), None)
    return [(path, (content or '').splitlines(), None)]


def _command(args: Any) -> str | None:
    if not isinstance(args, dict):
        return None
    value = args.get('command', args.get('cmd', args.get('script')))
    if isinstance(value, list):
        value = ' '.join(str(v) for v in value)
    return value if isinstance(value, str) else None


def _exit_ok(payload: dict, result: Any, fallback: bool) -> bool:
    for source in (payload, result if isinstance(result, dict) else {}):
        for key in ('exit_code', 'returncode', 'exit_status', 'status_code'):
            if isinstance(source.get(key), int) and not isinstance(source.get(key), bool):
                return source[key] == 0
    return fallback


def _coverage(raw) -> dict:
    out = {}
    for key, value in (raw or {}).items() if isinstance(raw, dict) else []:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            name = {'mc_dc': 'mcdc', 'mc/dc': 'mcdc', 'decision': 'branch', 'line': 'statement'}.get(key.lower(), key.lower())
            out[name] = value / 100.0 if value > 1 else float(value)
    return out


def _passed(payload: dict) -> bool:
    if isinstance(payload.get('passed'), bool):
        return payload['passed']
    status = str(payload.get('status', payload.get('result', ''))).lower()
    return status in ('passed', 'pass', 'success', 'ok', 'green')


def extract(events: list, manifest: dict, metadata: dict | None = None) -> Facts:
    metadata = metadata or {}
    events = sorted(events, key=lambda e: e.get('seq', 0))
    by_seq = {e.get('seq'): e for e in events}
    context = _context(events, metadata, manifest)
    edits: list[Edit] = []
    verifications: list[Verification] = []
    reviews: list[Review] = []

    def add_edit(seq, path, added, removed, req_ids, tool, source):
        info = classify_path(path, manifest)
        edits.append(Edit(seq=seq, path=info['path'], component=info['component'], asil=info['asil'],
                          is_test=info['is_test'], added=added, removed=removed,
                          requirement_ids=req_ids or context.requirement_ids, tool=tool, source=source,
                          path_asil=info['asil']))

    for e in events:
        kind, p = e.get('kind', ''), e.get('payload') or {}
        if kind == 'file.edit':
            req = _as_list(p.get('requirement_ids'))
            if isinstance(p.get('diff'), str) and not p.get('path'):
                for path, (a, r) in parse_diff(p['diff']).items():
                    add_edit(e['seq'], path, a, r, req, e.get('name', 'file.edit'), 'explicit')
            elif p.get('path'):
                if isinstance(p.get('diff'), str):
                    parsed = parse_diff(p['diff'])
                    a, r = next(iter(parsed.values()), ([], []))
                else:
                    a, r = _as_list(p.get('added')), (_as_list(p.get('removed')) if 'removed' in p else None)
                add_edit(e['seq'], p['path'], a, r, req, e.get('name', 'file.edit'), 'explicit')
        elif kind in ('verification.result', 'verification.completed'):
            verifications.append(Verification(
                seq=e['seq'], type=str(p.get('type', 'unit_test')), passed=_passed(p),
                tool=str(p.get('tool') or e.get('name') or 'unknown'),
                qualified=p.get('qualified') if isinstance(p.get('qualified'), bool) else None,
                coverage=_coverage(p.get('coverage')), command=p.get('command'), source='explicit',
                requirements=_as_list(p.get('requirements', p.get('verifies')))))
        elif kind == 'review.completed':
            approved = p.get('approved') if isinstance(p.get('approved'), bool) else str(p.get('decision', '')).lower() == 'approved'
            reviews.append(Review(seq=e['seq'], reviewer=p.get('reviewer'), approved=approved))

    # An instrumented harness reports edits/verification explicitly; do not double count its tool calls.
    has_explicit_edits = bool(edits)
    explicit_types = {v.type for v in verifications}
    trace = build_trace('safety', events)
    for call in trace.tool_calls:
        if not call.ok or call.end_seq is None:
            continue
        args = call.arguments if isinstance(call.arguments, dict) else {}
        after = (by_seq.get(call.end_seq) or {}).get('payload') or {}
        if EDIT_TOOL.search(call.name) and not READ_TOOL.match(call.name):
            if has_explicit_edits:
                continue
            for path, added, removed in _edits_from_arguments(args):
                add_edit(call.end_seq, path, added, removed, _as_list(args.get('requirement_ids')), call.name, 'inferred')
            continue
        command = _command(args)
        if command or call.name == 'run_tests':
            vtype = next((t for t, rx in VERIFY_PATTERNS if command and rx.search(command)),
                         'unit_test' if call.name == 'run_tests' else None)
            if vtype and vtype not in explicit_types and (SHELL_TOOL.search(call.name) or call.name == 'run_tests'):
                verifications.append(Verification(
                    seq=call.end_seq, type=vtype, passed=_exit_ok(after, call.result, call.ok), tool=call.name,
                    qualified=None, coverage=_coverage(after.get('coverage')), command=command, source='inferred'))
    edits.sort(key=lambda x: (x.seq, x.path))
    verifications.sort(key=lambda v: v.seq)
    return Facts(edits=edits, verifications=verifications, reviews=reviews, context=context,
                 last_seq=max((e.get('seq', 0) for e in events), default=0))


def _context(events: list, metadata: dict, manifest: dict) -> Context:
    ctx = Context()
    start = next((e for e in events if e.get('kind') == 'agent.start'), None)
    p = (start or {}).get('payload') or {}
    ctx.start_seq = start.get('seq') if start else None
    goal = p.get('goal')
    goal_text = goal.get('text') if isinstance(goal, dict) else goal
    goal_id = goal.get('id') if isinstance(goal, dict) else None
    ctx.goal = goal_text or p.get('task') or metadata.get('task')
    ids = _as_list(p.get('requirements')) + _as_list(p.get('requirement_ids')) + _as_list(metadata.get('requirements'))
    pattern = re.compile(manifest['requirement_pattern'])
    for text in (goal_id, ctx.goal):
        if isinstance(text, str):
            ids += pattern.findall(text)
    ctx.requirement_ids = sorted(set(ids))
    ctx.initiator = p.get('initiator') or p.get('user') or p.get('requested_by') or metadata.get('initiator') or metadata.get('user')
    scope = p.get('scope') or p.get('allowed_paths') or metadata.get('scope')
    ctx.scope = _as_list(scope) or None
    ctx.model = p.get('model') or metadata.get('model') or next(
        (e.get('name') for e in events if e.get('kind') == 'llm.before' and e.get('name')), None)
    ctx.harness = p.get('harness') or p.get('harness_version') or metadata.get('harness') or metadata.get('harness_version')
    return ctx
