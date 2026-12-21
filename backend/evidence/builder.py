"""Turn a recorded Claude Code session log into an Evidence Pack v0, and replay its edit order.

    from backend.evidence.builder import build_from_log, replay_log
    pack = build_from_log('session.jsonl', repository='github.com/acme/robot', head_commit=sha)

Ordering. Every prompt and every tool call takes the next ``seq`` in the order its first hook
record was appended (a tool call's PreToolUse, a prompt's UserPromptSubmit). An edit and a test
run share the ``seq`` of the tool call that made them, so "the last edit" is the highest
``trajectory.edits[].seq`` and "tests after the last edit" is a run with a higher ``seq``.

What goes in the pack by default is hashes, paths, tool names, statuses, exit codes and Bash
commands with secrets masked. Prompt text and edit hunk text go in only when they were recorded
(``--with-content`` on the hook) and the build asks for them (``include_content``).
"""
from __future__ import annotations

import hashlib
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from .pack import FORMAT, SCHEMA_SHA256, SCHEMA_VERSION, PackError, _when, with_digest
from .recorder import AGENT_TOOLS, FILE_TOOLS, LOG_VERSION, SHELL_TOOLS, read_log, sha256_json, sha256_text

RECORDER_NAME = 'agent-tracer evidence hook'
CHECK_ID = 'TESTS-AFTER-LAST-EDIT'

# (name, verification type, regex matched at the start of one shell command segment).
DEFAULT_TEST_PATTERNS = [
    ('pytest', 'unit_test', r'(python[0-9.]*\s+-m\s+)?(pytest|py\.test)\b'),
    ('unittest', 'unit_test', r'python[0-9.]*\s+-m\s+(unittest|nose2?)\b'),
    ('tox', 'other', r'(tox|nox)\b'),
    ('npm-test', 'unit_test', r'(npm|pnpm|yarn|bun)\s+(run\s+)?test\b'),
    ('jest', 'unit_test', r'(jest|vitest|mocha|ava|karma)\b'),
    ('go-test', 'unit_test', r'go\s+test\b'),
    ('cargo-test', 'unit_test', r'cargo\s+(test|nextest)\b'),
    ('ctest', 'other', r'ctest\b'),
    ('colcon-test', 'other', r'colcon\s+test\b'),
    ('catkin-test', 'other', r'catkin\s+(run_tests|test)\b|catkin_make\s+run_tests\b'),
    ('launch-test', 'integration_test', r'(launch_test|ros2\s+launch_test)\b'),
    ('bazel-test', 'other', r'(bazel|bazelisk)\s+test\b'),
    ('make-test', 'other', r'make\s+(.*\s)?(test|check)\b'),
    ('maven', 'unit_test', r'(mvn|\./mvnw)\s+(.*\s)?(test|verify)\b'),
    ('gradle', 'unit_test', r'(gradle|\./gradlew)\s+(.*\s)?(test|check)\b'),
    ('dotnet-test', 'unit_test', r'dotnet\s+test\b'),
    ('rspec', 'unit_test', r'(bundle\s+exec\s+)?(rspec|rake\s+test)\b'),
    ('phpunit', 'unit_test', r'(vendor/bin/)?phpunit\b'),
    ('swift-test', 'unit_test', r'swift\s+test\b'),
]
# Wrappers stripped from the start of a segment before the patterns are tried.
_PREFIX = re.compile(r'^(?:[A-Za-z_][A-Za-z0-9_]*=\S*\s+|time\s+|timeout\s+\S+\s+|xvfb-run\s+(?:-a\s+)?|'
                     r'(?:uv|poetry|pipenv|pdm|hatch)\s+run\s+|npx\s+|bunx\s+|pnpm\s+exec\s+|'
                     r'nice\s+|stdbuf\s+\S+\s+|env\s+)+')
_SEGMENTS = re.compile(r'\s*(?:&&|\|\||;|\n|(?<!\|)\|(?!\|))\s*')
_MASKING = re.compile(r'\|\|\s*(true|:|exit\s+0)\b|;\s*(true|exit\s+0)\s*$')

DEFAULT_TEST_PATH = re.compile(r'(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[A-Za-z0-9]+$|'
                               r'\.(test|spec)\.[A-Za-z0-9]+$|(^|/)conftest\.py$')

BASE_LIMITATIONS = [
    'Recorded from Claude Code hooks: files changed by Bash commands or outside Claude Code are not listed as edits.',
    'change.files lists files edited in the recorded session; it is not the git diff of head_commit.',
    'Test runs are Bash commands that matched a test pattern; a test run outside the session is not shown.',
    'Prompts, tool inputs and outputs are kept as SHA-256 hashes; the text stays with the person who recorded it.',
]


def compile_patterns(extra=(), *, defaults: bool = True) -> list[tuple[str, str, re.Pattern, bool]]:
    """(name, type, regex, anchored) for the default patterns plus user regexes (searched anywhere)."""
    out = [(n, t, re.compile(p), True) for n, t, p in DEFAULT_TEST_PATTERNS] if defaults else []
    for i, pattern in enumerate(extra):
        out.append((f'custom-{i + 1}', 'unit_test', re.compile(pattern), False))
    return out


def match_test(command: str, patterns) -> tuple[str, str] | None:
    """(pattern name, verification type) when a shell command runs tests, else None."""
    if not isinstance(command, str):
        return None
    for name, kind, regex, anchored in patterns:
        if not anchored and regex.search(command):
            return name, kind
    segments = [_PREFIX.sub('', s.strip()) for s in _SEGMENTS.split(command) if s and s.strip()]
    for segment in segments:
        for name, kind, regex, anchored in patterns:
            if anchored and regex.match(segment):
                return name, kind
    return None


def exit_status_may_be_masked(command: str) -> bool:
    """True when `|| true`, `; exit 0` or a pipeline can hide the test command's exit code."""
    if not isinstance(command, str):
        return False
    return bool(_MASKING.search(command)) or bool(re.search(r'(?<!\|)\|(?!\|)', command))


def _token(value, fallback):
    return value if isinstance(value, str) and re.fullmatch(r'\S{1,256}', value) else fallback


def _clean_text(value, limit=4000):
    if not isinstance(value, str) or not value:
        return None
    return value if len(value) <= limit else value[:limit - 20] + ' ... [truncated]'


def collect(records: list[dict]) -> dict:
    """Prompts, tool calls (with their completion) and session facts, in seq order."""
    seq = 0
    prompts, calls, order = [], {}, []
    facts = {'started_at': None, 'ended_at': None, 'model': None, 'source': None, 'session_id': None,
             'cwd': None, 'first_event': records[0]['event'] if records else None, 'newer_log_version': False}
    for index, rec in enumerate(records):
        event, at = rec.get('event'), rec.get('recorded_at')
        facts['session_id'] = facts['session_id'] or rec.get('session_id')
        if isinstance(rec.get('v'), int) and rec['v'] > LOG_VERSION:
            facts['newer_log_version'] = True
        if isinstance(at, str):
            facts['started_at'] = facts['started_at'] or at
            facts['ended_at'] = at
        if isinstance(rec.get('cwd'), str) and rec['cwd']:
            facts['cwd'] = facts['cwd'] or rec['cwd']
        if event == 'SessionStart':
            facts['model'] = rec.get('model') or facts['model']
            facts['source'] = facts['source'] or rec.get('source')
        elif event == 'UserPromptSubmit' and isinstance(rec.get('prompt_sha256'), str):
            prompts.append({'seq': seq, 'at': at, 'role': 'user', 'sha256': rec['prompt_sha256'],
                            'text': rec.get('prompt_text'), 'redacted': rec.get('prompt_redacted')})
            seq += 1
        elif event in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure', 'PermissionDenied'):
            key = rec.get('tool_use_id') or f'_unpaired-{index}'
            call = calls.get(key)
            if call is None or (event == 'PreToolUse' and call['pre'] is not None):
                if call is not None:  # a repeated tool_use_id: keep both calls
                    key = f'{key}#{index}'
                call = calls[key] = {'seq': seq, 'key': key, 'call_id': rec.get('tool_use_id'), 'pre': None,
                                     'post': None, 'pre_index': index, 'post_index': None}
                order.append(key)
                seq += 1
                if rec.get('subagent_prompt_sha256'):
                    prompts.append({'seq': seq, 'at': at, 'role': 'subagent', 'sha256': rec['subagent_prompt_sha256'],
                                    'text': rec.get('subagent_prompt_text'), 'redacted': None})
                    seq += 1
            if event == 'PreToolUse':
                call['pre'] = rec
            elif call['post'] is None:
                call['post'], call['post_index'] = rec, index
    return {'prompts': prompts, 'calls': [calls[k] for k in order], 'facts': facts}


def _tool_of(call):
    for rec in (call['post'], call['pre']):
        if rec and isinstance(rec.get('tool'), str):
            return rec['tool']
    return 'unknown'


def _field(call, name):
    for rec in (call['post'], call['pre']):
        if rec and rec.get(name) is not None:
            return rec[name]
    return None


def _status(call):
    post = call['post']
    if post is None:
        return 'unknown'
    return post.get('status') if post.get('status') in ('ok', 'error', 'denied') else 'unknown'


def edits_of(collected: dict, *, is_test_path=DEFAULT_TEST_PATH, include_content: bool = False) -> list[dict]:
    """One edit per successful file-tool call, in seq order, with before/after hashes and hunks."""
    edits = []
    for call in collected['calls']:
        tool = _tool_of(call)
        path = _field(call, 'path')
        if tool not in FILE_TOOLS or _status(call) != 'ok' or not isinstance(path, str) or not path:
            continue
        before = (call['pre'] or {}).get('before') or {}
        after = (call['post'] or {}).get('after') or {}
        hunks = (call['post'] or {}).get('hunks') or []
        if after.get('exists') is False:
            operation = 'delete'
        elif before.get('exists') is False:
            operation = 'create'
        else:
            operation = 'modify'
        hashed = [{k: v for k, v in h.items() if k not in ('old_text', 'new_text')} for h in hunks if isinstance(h, dict)]
        edit = {'seq': call['seq'], 'at': call['post'].get('recorded_at'), 'path': path, 'operation': operation,
                'tool': tool, 'call_id': call['call_id'],
                'diff_sha256': sha256_json({'path': path, 'tool': tool, 'hunks': hashed}),
                'lines_added': sum(h.get('new_lines', 0) for h in hashed),
                'lines_removed': sum(h.get('old_lines', 0) for h in hashed),
                'is_test': bool(is_test_path.search(path)),
                'hunks': hunks if include_content else hashed,
                'before_sha256': before.get('sha256'), 'after_sha256': after.get('sha256'),
                'post_index': call['post_index']}
        edits.append(edit)
    return edits


def chain_breaks(edits: list[dict]) -> list[dict]:
    """Edits whose file did not start from the hash the previous recorded edit left behind."""
    last, breaks = {}, []
    for edit in edits:
        prev = last.get(edit['path'])
        before = edit.get('before_sha256')
        if prev is not None and before is not None and prev['after_sha256'] is not None and before != prev['after_sha256']:
            breaks.append({'seq': edit['seq'], 'path': edit['path'], 'previous_seq': prev['seq']})
        last[edit['path']] = edit
    return breaks


def verification_of(collected: dict, patterns) -> tuple[list[dict], list[str]]:
    """Recorded test runs (shell commands that matched a pattern) and notes on runs left out."""
    runs, notes = [], []
    for call in collected['calls']:
        if _tool_of(call) not in SHELL_TOOLS:
            continue
        command = _field(call, 'command')
        match = match_test(command, patterns)
        if not match:
            continue
        post = call['post']
        if _field(call, 'background'):
            notes.append(f'Test command at seq {call["seq"]} ran in the background; its result is not recorded.')
            continue
        if post is None or post.get('status') not in ('ok', 'error') or (
                post.get('status') == 'error' and not isinstance(post.get('exit_code'), int) and not post.get('interrupted')):
            notes.append(f'Test command at seq {call["seq"]} has no recorded exit status.')
            continue
        exit_code = post.get('exit_code')
        passed = post.get('status') == 'ok' and exit_code in (0, None) and not post.get('interrupted')
        run = {'id': f'run-{call["seq"]}', 'seq': call['seq'], 'type': match[1], 'passed': passed, 'source': 'recorded',
               'tool': match[0], 'command': _clean_text(command)}
        start, end = (call['pre'] or {}).get('recorded_at'), post.get('recorded_at')
        if _when(start) is not None:
            run['started_at'] = start
        if isinstance(end, str) and _when(end) is not None and (
                _when(start) is None or _when(end) >= _when(start)):
            run['finished_at'] = end
        if isinstance(exit_code, int):
            run['x-exit_code'] = exit_code
        if post.get('interrupted'):
            run['x-interrupted'] = True
        if exit_status_may_be_masked(command):
            run['x-exit_status_may_be_masked'] = True
        runs.append(run)
    return runs, notes


def ran_tests_after_last_edit(pack: dict) -> bool | None:
    """True/False when the pack has edits: did a recorded test run start after the last edit? None without edits.

    Reads only the pack, by the rule in docs/evidence-pack.md: the last edit is the highest
    ``trajectory.edits[].seq``; a run verifies it when its ``seq`` is higher.
    """
    edits = [e for e in (pack.get('trajectory') or {}).get('edits') or [] if isinstance(e.get('seq'), int)]
    if not edits:
        return None
    last = max(e['seq'] for e in edits)
    return any(isinstance(v.get('seq'), int) and v['seq'] > last for v in pack.get('verification') or [])


def _check(pack: dict, at: str, version: str) -> dict:
    check = {'id': CHECK_ID, 'name': 'Tests ran after the last edit', 'engine': 'agent-tracer evidence build',
             'engine_version': version, 'at': at}
    edits = (pack.get('trajectory') or {}).get('edits') or []
    if not edits:
        return dict(check, status='not_run', summary='No edits were recorded in this session.')
    last = max(edits, key=lambda e: e['seq'])
    after = [v for v in pack.get('verification') or [] if v.get('seq', -1) > last['seq']]
    if not after:
        return dict(check, status='fail', summary=f'No test command ran after the last edit (seq {last["seq"]}).',
                    findings=[{'severity': 'warning', 'message': 'No recorded test run after the last edit.',
                               'evidence_seqs': [last['seq']], 'paths': [last['path']]}])
    final = after[-1]
    seqs = [last['seq'], final['seq']]
    if not final['passed']:
        return dict(check, status='fail', summary=f'Tests ran after the last edit, but the last run (seq {final["seq"]}) failed.',
                    findings=[{'severity': 'warning', 'message': 'The last test run after the last edit failed.',
                               'evidence_seqs': seqs}])
    if final.get('x-exit_status_may_be_masked'):
        return dict(check, status='warn', summary=f'The last test run (seq {final["seq"]}) passed, but its command can hide a failing exit code.',
                    findings=[{'severity': 'warning', 'message': 'Exit status may be masked by a pipe or "|| true".',
                               'evidence_seqs': seqs}])
    return dict(check, status='pass', summary=f'Tests passed at seq {final["seq"]}, after the last edit at seq {last["seq"]}.',
                findings=[{'severity': 'info', 'message': 'Last edit and the passing test run after it.', 'evidence_seqs': seqs}])


def _drop_none(d: dict) -> dict:
    return {k: v for k, v in d.items() if v is not None}


def _files(edits: list[dict]) -> list[dict]:
    files = {}
    for edit in edits:
        f = files.get(edit['path'])
        if f is None:
            f = files[edit['path']] = {'path': edit['path'], 'first': edit['operation'], 'last': edit['operation'],
                                       'lines_added': 0, 'lines_removed': 0, 'is_test': edit['is_test'], 'sha': None}
        f['last'] = edit['operation']
        f['lines_added'] += edit['lines_added']
        f['lines_removed'] += edit['lines_removed']
        f['sha'] = edit['after_sha256']
    out = []
    for f in files.values():
        if f['first'] == 'create' and f['last'] == 'delete':
            continue  # created and removed again inside the session
        change_type = 'deleted' if f['last'] == 'delete' else 'added' if f['first'] == 'create' else 'modified'
        entry = {'path': f['path'], 'change_type': change_type, 'lines_added': f['lines_added'],
                 'lines_removed': f['lines_removed'], 'is_test': f['is_test']}
        if change_type != 'deleted' and f['sha']:
            entry['sha256_after'] = f['sha']
        out.append(entry)
    return out


def _generator_version() -> str:
    from ..cli import version
    return version()


def build_pack(records: list[dict], *, repository: str, head_commit: str, base_commit: str | None = None,
               branch: str | None = None, title: str | None = None, test_patterns=None, include_content: bool = False,
               created_at: str | None = None, log_sha256: str | None = None, skipped_lines: int = 0,
               generator_version: str | None = None) -> dict:
    """A sealed evidence pack for one recorded session. Raises PackError when there is nothing to build."""
    if not records:
        raise PackError('the session log has no hook records')
    version = generator_version or _generator_version()
    created_at = created_at or datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    patterns = compile_patterns() if test_patterns is None else test_patterns
    collected = collect(records)
    facts = collected['facts']
    edits = edits_of(collected, include_content=include_content)
    runs, notes = verification_of(collected, patterns)
    session_id = _token(facts['session_id'], 'unknown-session')
    log_sha256 = log_sha256 or sha256_json(records)

    prompts = []
    for p in collected['prompts']:
        entry = {'seq': p['seq'], 'at': p['at'], 'role': p['role'], 'sha256': p['sha256']}
        if include_content and isinstance(p.get('text'), str):
            entry.update(text=p['text'], redacted=bool(p.get('redacted')))
        else:
            entry['redacted'] = True  # text withheld; the hash still identifies it
        prompts.append(_drop_none(entry))
    tool_calls = []
    for call in collected['calls']:
        tool = _tool_of(call)
        post = call['post'] or {}
        entry = {'seq': call['seq'], 'at': (call['pre'] or post).get('recorded_at'), 'tool': tool,
                 'call_id': _token(call['call_id'], None), 'status': _status(call),
                 'input_sha256': _field(call, 'input_sha256'), 'output_sha256': post.get('output_sha256'),
                 'summary': _clean_text(_field(call, 'command') if tool in SHELL_TOOLS else _field(call, 'path')),
                 'x-exit_code': post.get('exit_code'), 'x-error_sha256': post.get('error_sha256'),
                 'x-duration_ms': post.get('duration_ms'), 'x-agent_id': _field(call, 'agent_id'),
                 'x-agent_type': _field(call, 'agent_type'),
                 'x-subagent_type': _field(call, 'subagent_type') if tool in AGENT_TOOLS else None}
        tool_calls.append(_drop_none(entry))
    pack_edits = []
    for e in edits:
        entry = {'seq': e['seq'], 'at': e['at'], 'path': e['path'], 'operation': e['operation'], 'tool': e['tool'],
                 'call_id': _token(e['call_id'], None), 'diff_sha256': e['diff_sha256'],
                 'lines_added': e['lines_added'], 'lines_removed': e['lines_removed'], 'is_test': e['is_test'],
                 'x-hunks': e['hunks'], 'x-before_sha256': e['before_sha256'], 'x-after_sha256': e['after_sha256']}
        pack_edits.append(_drop_none(entry))

    limitations = list(BASE_LIMITATIONS)
    complete = facts['first_event'] == 'SessionStart' and facts['source'] in ('startup', 'clear') and not skipped_lines
    if not complete:
        limitations.append('The recorder did not see this session from its start (no SessionStart startup record, '
                           'a resumed session, or unreadable log lines), so earlier activity may be missing.')
    if skipped_lines:
        limitations.append(f'{skipped_lines} log line(s) could not be read and were left out.')
    if facts['newer_log_version']:
        limitations.append('The log was written by a newer recorder; fields this builder does not know were ignored.')
    for brk in chain_breaks(edits):
        limitations.append(f'{brk["path"]} changed between the edits at seq {brk["previous_seq"]} and seq {brk["seq"]} '
                           'without a recorded edit (for example by a Bash command).')
    limitations.extend(notes)
    overlapping = [e['seq'] for e in edits
                   if any(c['pre_index'] < e['post_index'] and c['seq'] > e['seq'] for c in collected['calls'])]
    if overlapping:
        limitations.append('Some tool calls started before an earlier edit finished (edits at seq '
                           f'{", ".join(map(str, overlapping[:10]))}); order is the order calls were issued.')

    session = _drop_none({'session_id': session_id, 'source': 'claude-code-hooks', 'started_at': facts['started_at'],
                          'ended_at': facts['ended_at'], 'trace_sha256': log_sha256})
    change = _drop_none({'repository': repository, 'head_commit': head_commit, 'base_commit': base_commit,
                         'branch': branch, 'title': title, 'files': _files(edits) or None})
    pack = {
        'format': FORMAT,
        'schema_version': SCHEMA_VERSION,
        'schema_sha256': SCHEMA_SHA256,
        'pack_id': f'claude-code-{sha256_text(session_id)[:16]}-{log_sha256[:12]}',
        'created_at': created_at,
        'generator': {'name': 'agent-tracer', 'version': version},
        'change': change,
        'agent': _drop_none({'name': 'claude-code', 'provider': 'Anthropic', 'harness': 'Claude Code',
                             'model': facts['model']}),
        'sessions': [session],
        'trajectory': {'recorder': {'name': RECORDER_NAME, 'version': version, 'mode': 'hooks'},
                       'complete': complete, 'prompts': prompts, 'tool_calls': tool_calls, 'edits': pack_edits},
        'verification': runs,
        'limitations': limitations,
    }
    pack['checks'] = [_drop_none(_check(pack, created_at, version))]
    pack['trajectory']['x-tests_after_last_edit'] = ran_tests_after_last_edit(pack)
    return with_digest(pack)


def _log_bytes_sha256(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_log(path) -> tuple[list[dict], int, str]:
    try:
        records, skipped = read_log(path)
        return records, skipped, _log_bytes_sha256(path)
    except OSError as exc:
        raise PackError(f'cannot read {path}: {exc}') from exc


def build_from_log(path, **kwargs) -> dict:
    records, skipped, digest = load_log(path)
    return build_pack(records, log_sha256=digest, skipped_lines=skipped, **kwargs)


def _git(repo_dir, *args) -> str | None:
    try:
        out = subprocess.run(['git', '-C', str(repo_dir), *args], capture_output=True, text=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() if out.returncode == 0 and out.stdout.strip() else None


def strip_userinfo(url: str) -> str:
    """Drop user:password@ from a remote URL so a token in it never reaches the pack."""
    return re.sub(r'^([A-Za-z][A-Za-z0-9+.-]*://)[^/@\s]*@', r'\1', url)


def git_info(repo_dir) -> dict:
    """repository, head_commit, branch for a checkout (missing keys when git cannot tell)."""
    info = {}
    head = _git(repo_dir, 'rev-parse', 'HEAD')
    if head and re.fullmatch(r'[0-9a-f]{40}|[0-9a-f]{64}', head):
        info['head_commit'] = head
    remote = _git(repo_dir, 'config', '--get', 'remote.origin.url')
    top = _git(repo_dir, 'rev-parse', '--show-toplevel')
    if remote:
        info['repository'] = strip_userinfo(remote)
    elif top:
        info['repository'] = Path(top).name
    branch = _git(repo_dir, 'rev-parse', '--abbrev-ref', 'HEAD')
    if branch and branch != 'HEAD':
        info['branch'] = branch
    return info


def replay_log(path, *, root=None, pack: dict | None = None) -> dict:
    """Re-derive the edit order from a session log and check it.

    - ``order``: the edits as (seq, path, tool, call_id, operation), from the log alone.
    - ``chain_breaks``: edits whose file did not start where the previous recorded edit left it.
    - ``pack_order_matches``: with ``pack``, whether its ``trajectory.edits`` list the same edits in
      the same order.
    - ``content``: with ``root`` (a checkout at the session's starting state) and a log recorded
      with content, each edit re-applied in memory, in order, and its result compared with the
      file hash recorded after the edit. Nothing under ``root`` is written.
    """
    records, skipped, _ = load_log(path)
    edits = edits_of(collect(records), include_content=True)
    order = [{'seq': e['seq'], 'path': e['path'], 'tool': e['tool'], 'call_id': e['call_id'],
              'operation': e['operation']} for e in edits]
    result = {'order': order, 'chain_breaks': chain_breaks(edits), 'skipped_lines': skipped}
    if pack is not None:
        recorded = [(e.get('seq'), e.get('path'), e.get('call_id'), e.get('operation'))
                    for e in (pack.get('trajectory') or {}).get('edits') or []]
        result['pack_order_matches'] = recorded == [(o['seq'], o['path'], o['call_id'], o['operation']) for o in order]
    if root is not None:
        result['content'] = _replay_content(edits, Path(root))
    return result


def _replay_content(edits, root: Path) -> list[dict]:
    files, out = {}, []
    for edit in edits:
        item = {'seq': edit['seq'], 'path': edit['path']}
        target = Path(edit['path'])
        if target.is_absolute():
            out.append(dict(item, result='skipped', reason='path is outside the session directory'))
            continue
        if edit['path'] not in files:
            src = root / target
            files[edit['path']] = src.read_bytes().decode('utf-8', 'surrogateescape') if src.is_file() else None
        current = files[edit['path']]
        hunks = edit['hunks']
        if edit['tool'] == 'NotebookEdit' or any('new_text' not in h for h in hunks):
            out.append(dict(item, result='skipped', reason='hunk text was not recorded (use --with-content)'))
            files[edit['path']] = None
            continue
        if edit['operation'] == 'delete':
            files[edit['path']] = None
            out.append(dict(item, result='ok'))
            continue
        try:
            if edit['tool'] == 'Write':
                current = hunks[0]['new_text']
            else:
                for h in hunks:
                    old = h.get('old_text', '')
                    if current is None or old not in current:
                        raise ValueError('old text not found')
                    current = current.replace(old, h['new_text'], -1 if h.get('replace_all') else 1)
        except ValueError as exc:
            out.append(dict(item, result='mismatch', reason=str(exc)))
            files[edit['path']] = None
            continue
        files[edit['path']] = current
        got = hashlib.sha256(current.encode('utf-8', 'surrogateescape')).hexdigest()
        if edit['after_sha256'] is None:
            out.append(dict(item, result='skipped', reason='no file hash was recorded after the edit'))
        elif got == edit['after_sha256']:
            out.append(dict(item, result='ok'))
        else:
            out.append(dict(item, result='mismatch', reason='file hash after replay differs from the recorded one'))
    return out
