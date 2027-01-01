"""Record a Claude Code session for an evidence pack, one JSON line per hook event.

Claude Code runs ``agent-tracer evidence hook`` for each configured hook event and passes the
event as JSON on stdin. The hook keeps what an evidence pack needs (which prompt, which tool
call, which file, the order) and appends it to ``<log dir>/<session>.jsonl``:

- prompts, tool inputs, tool outputs and errors as SHA-256 hashes, never their text;
- file paths, and the SHA-256 of a file before and after each Write/Edit;
- per-hunk hashes of an edit (``old_string``/``new_string``, or the written content);
- Bash commands with secrets masked (they are what a reviewer reads to see which tests ran),
  their exit code and whether they were interrupted.

``--with-content`` (or ``AGENT_TRACER_EVIDENCE_CONTENT=1``) also keeps prompt text and edit hunk
text, secrets masked, so ``evidence replay --root`` can re-apply the edits. Nothing is ever read
from the environment except agent-tracer's own settings, so environment secrets cannot reach the
log.

The hook must never disturb the session: every failure is a note on stderr and exit code 0, the
hook bounds its own run time, and it prints nothing on stdout (Claude Code reads stdout as hook
output). Appends take an advisory lock and go out in one ``write`` on an ``O_APPEND`` descriptor,
so concurrent hooks (Claude Code fires PostToolUse concurrently for parallel tool calls) never
interleave lines.

The mapping from hook input fields to log fields is ``HOOK_FIELDS`` below; the field names come
from https://code.claude.com/docs/en/hooks (see docs/design/2026-12-21-claude-code-recorder.md).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

LOG_VERSION = 1
CONTENT_ENV = 'AGENT_TRACER_EVIDENCE_CONTENT'
LOG_DIR_ENV = 'AGENT_TRACER_EVIDENCE_DIR'
MAX_STDIN_BYTES = 64 * 1024 * 1024
MAX_HASH_FILE_BYTES = 32 * 1024 * 1024
MAX_COMMAND_CHARS = 4000
MAX_TEXT_CHARS = 200_000
LOCK_WAIT_SECONDS = 2.0
HOOK_TIME_LIMIT_SECONDS = 5

# Tools whose successful call changes one file. NotebookEdit and MultiEdit are not in the hooks
# reference's tool_input tables (checked 2026-12-21); their field names are taken from the tool
# definitions and are handled best effort.
FILE_TOOLS = {'Write', 'Edit', 'MultiEdit', 'NotebookEdit'}
SHELL_TOOLS = {'Bash', 'PowerShell'}
AGENT_TOOLS = {'Agent', 'Task'}  # 'Task' is the subagent tool's earlier name

# Hook event -> the event-specific input fields the recorder reads (all events also carry
# session_id, transcript_path, cwd, hook_event_name; tool events carry tool_use_id).
# "documented" means the field is in the hooks reference; the others are best effort.
HOOK_FIELDS = {
    'SessionStart': {'documented': ['source', 'model', 'agent_type'], 'best_effort': []},
    'UserPromptSubmit': {'documented': ['prompt', 'prompt_id'], 'best_effort': []},
    'PreToolUse': {'documented': ['tool_name', 'tool_input', 'tool_use_id', 'agent_id', 'agent_type'],
                   'best_effort': ['tool_input.edits (MultiEdit)', 'tool_input.notebook_path (NotebookEdit)']},
    'PostToolUse': {'documented': ['tool_name', 'tool_input', 'tool_response', 'tool_use_id', 'duration_ms'],
                    'best_effort': ['tool_response.interrupted (Bash)', 'tool_response as "Exit code N" text']},
    'PostToolUseFailure': {'documented': ['tool_name', 'tool_input', 'tool_use_id', 'error', 'is_interrupt',
                                          'duration_ms'],
                           'best_effort': ['exit code parsed from the "Exit code N" first line of error']},
    'PermissionDenied': {'documented': ['tool_name', 'tool_input', 'tool_use_id', 'reason'], 'best_effort': []},
    'Stop': {'documented': ['stop_hook_active'], 'best_effort': []},
    'SubagentStop': {'documented': ['stop_hook_active', 'agent_id', 'agent_type'], 'best_effort': []},
    'SessionEnd': {'documented': ['reason'], 'best_effort': []},
}
EXIT_CODE = re.compile(r'^\s*Exit code (-?\d+)')


class HookTimeout(Exception):
    pass


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8', 'surrogatepass')).hexdigest()


def sha256_json(value) -> str:
    """Hash of a JSON value in agent-tracer-c14n-v0 form (sorted keys, compact, UTF-8)."""
    return sha256_text(json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False, default=str))


def file_state(path: str | None) -> dict:
    """{'exists': bool, 'sha256': hex} for a regular file; no sha256 when it is too big or unreadable."""
    if not path:
        return {}
    try:
        p = Path(path)
        if not p.is_file():
            return {'exists': p.exists()}
        if p.stat().st_size > MAX_HASH_FILE_BYTES:
            return {'exists': True, 'too_large': True}
        digest = hashlib.sha256()
        with open(p, 'rb') as handle:
            for chunk in iter(lambda: handle.read(1 << 20), b''):
                digest.update(chunk)
        return {'exists': True, 'sha256': digest.hexdigest()}
    except OSError:
        return {'unreadable': True}


def default_log_dir(env=None) -> Path:
    env = os.environ if env is None else env
    if env.get(LOG_DIR_ENV):
        return Path(env[LOG_DIR_ENV]).expanduser()
    home = Path(env.get('AGENT_TRACER_HOME') or Path.home() / '.agent-tracer').expanduser()
    return home / 'evidence' / 'claude-code'


def log_name(session_id: str) -> str:
    """A safe file name for a session ID; IDs with other characters get a hash suffix."""
    safe = re.sub(r'[^A-Za-z0-9._-]', '_', session_id)[:100].lstrip('.') or 'session'
    if safe != session_id:
        safe = f'{safe}-{sha256_text(session_id)[:12]}'
    return f'{safe}.jsonl'


def session_log_path(session_id: str, log_dir: Path | str | None = None) -> Path:
    return Path(log_dir if log_dir is not None else default_log_dir()) / log_name(session_id)


def _mask(text: str) -> str:
    from ..redact import redact_text
    return redact_text(text, 'secrets')[0]


def _bounded(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit] + f'... [{len(text) - limit} more chars]'


def _relative(path, cwd):
    """Path relative to the session directory when it is inside it, else as given."""
    if not isinstance(path, str) or not path:
        return None
    try:
        p, base = Path(path), Path(cwd) if isinstance(cwd, str) and cwd else None
        if base is not None and p.is_absolute():
            return p.relative_to(base).as_posix()
    except ValueError:
        pass
    return path.replace('\\', '/')


def _file_path(tool_input) -> str | None:
    if not isinstance(tool_input, dict):
        return None
    for key in ('file_path', 'notebook_path', 'path'):
        if isinstance(tool_input.get(key), str) and tool_input[key]:
            return tool_input[key]
    return None


def _lines(text) -> int:
    if not isinstance(text, str) or not text:
        return 0
    return text.count('\n') + (0 if text.endswith('\n') else 1)


def edit_hunks(tool_name: str, tool_input: dict, with_content: bool) -> list[dict]:
    """Per-hunk hashes (and text, when content is kept) of a file tool's input."""
    if not isinstance(tool_input, dict):
        return []
    if tool_name == 'Write':
        pairs = [(None, tool_input.get('content'), False)]
    elif tool_name == 'Edit':
        pairs = [(tool_input.get('old_string'), tool_input.get('new_string'), bool(tool_input.get('replace_all')))]
    elif tool_name == 'MultiEdit':
        pairs = [(e.get('old_string'), e.get('new_string'), bool(e.get('replace_all')))
                 for e in tool_input.get('edits') or [] if isinstance(e, dict)]
    elif tool_name == 'NotebookEdit':
        pairs = [(None, tool_input.get('new_source'), False)]
    else:
        return []
    hunks = []
    for old, new, replace_all in pairs:
        hunk = {'new_sha256': sha256_text(new if isinstance(new, str) else ''), 'new_lines': _lines(new)}
        if old is not None:
            hunk.update(old_sha256=sha256_text(old if isinstance(old, str) else ''), old_lines=_lines(old))
        if replace_all:
            hunk['replace_all'] = True
        if with_content:
            if isinstance(old, str):
                hunk['old_text'] = old
            if isinstance(new, str):
                hunk['new_text'] = new
        hunks.append(hunk)
    return hunks


def _base(event: dict, name: str) -> dict:
    rec = {'v': LOG_VERSION, 'recorded_at': now_iso(), 'event': name}
    for key in ('session_id', 'prompt_id', 'tool_use_id', 'agent_id', 'agent_type', 'permission_mode'):
        if isinstance(event.get(key), str) and event[key]:
            rec[key] = event[key]
    return rec


def _tool_part(event: dict, rec: dict, with_content: bool) -> None:
    tool, tool_input, cwd = event.get('tool_name'), event.get('tool_input'), event.get('cwd')
    if isinstance(tool, str):
        rec['tool'] = tool
    if tool_input is not None:
        rec['input_sha256'] = sha256_json(tool_input)
    if not isinstance(tool_input, dict):
        return
    if tool in SHELL_TOOLS and isinstance(tool_input.get('command'), str):
        rec['command'] = _bounded(_mask(tool_input['command']), MAX_COMMAND_CHARS)
        if tool_input.get('run_in_background'):
            rec['background'] = True
    elif tool in FILE_TOOLS:
        rec['path'] = _relative(_file_path(tool_input), cwd)
    elif tool in AGENT_TOOLS and isinstance(tool_input.get('prompt'), str):
        rec['subagent_prompt_sha256'] = sha256_text(tool_input['prompt'])
        if isinstance(tool_input.get('subagent_type'), str):
            rec['subagent_type'] = tool_input['subagent_type']
        if with_content:
            rec['subagent_prompt_text'] = _bounded(_mask(tool_input['prompt']), MAX_TEXT_CHARS)


def record_for(event: dict, *, with_content: bool = False) -> dict:
    """The log record for one hook event (pure apart from hashing the edited file)."""
    name = event.get('hook_event_name') if isinstance(event.get('hook_event_name'), str) else 'unknown'
    rec = _base(event, name)
    cwd = event.get('cwd') if isinstance(event.get('cwd'), str) else None
    if name == 'SessionStart':
        rec['cwd'] = cwd
        for key in ('source', 'model'):
            if isinstance(event.get(key), str):
                rec[key] = event[key]
    elif name == 'UserPromptSubmit':
        prompt = event.get('prompt') if isinstance(event.get('prompt'), str) else ''
        rec.update(cwd=cwd, prompt_sha256=sha256_text(prompt), prompt_chars=len(prompt))
        if with_content:
            masked = _mask(prompt)
            rec['prompt_text'] = _bounded(masked, MAX_TEXT_CHARS)
            rec['prompt_redacted'] = masked != prompt or len(masked) > MAX_TEXT_CHARS
    elif name in ('PreToolUse', 'PostToolUse', 'PostToolUseFailure', 'PermissionDenied'):
        rec['cwd'] = cwd
        _tool_part(event, rec, with_content)
        tool, tool_input = event.get('tool_name'), event.get('tool_input')
        if tool in FILE_TOOLS:
            state = file_state(_file_path(tool_input))
            if name == 'PreToolUse':
                rec['before'] = state
            else:
                rec['after'] = state
            if name == 'PostToolUse':
                rec['hunks'] = edit_hunks(tool, tool_input, with_content)
        if isinstance(event.get('duration_ms'), (int, float)) and not isinstance(event.get('duration_ms'), bool):
            rec['duration_ms'] = event['duration_ms']
        if name == 'PostToolUse':
            response = event.get('tool_response')
            rec['output_sha256'] = sha256_json(response)
            rec['status'] = 'ok'
            if isinstance(response, str):  # failed calls seen by managed-settings PostToolUse hooks
                match = EXIT_CODE.match(response)
                if match:
                    rec.update(status='error', exit_code=int(match.group(1)))
            elif tool in SHELL_TOOLS:
                interrupted = isinstance(response, dict) and bool(response.get('interrupted'))
                rec['exit_code'] = 0
                if interrupted:
                    rec['interrupted'] = True
        elif name == 'PostToolUseFailure':
            error = event.get('error') if isinstance(event.get('error'), str) else ''
            rec.update(status='error', error_sha256=sha256_text(error))
            match = EXIT_CODE.match(error)
            if match:
                rec['exit_code'] = int(match.group(1))
            if event.get('is_interrupt'):
                rec['interrupted'] = True
        elif name == 'PermissionDenied':
            rec['status'] = 'denied'
            if isinstance(event.get('reason'), str):
                rec['reason'] = _bounded(_mask(event['reason']), 400)
    elif name in ('Stop', 'SubagentStop'):
        rec['stop_hook_active'] = bool(event.get('stop_hook_active'))
    elif name == 'SessionEnd':
        if isinstance(event.get('reason'), str):
            rec['reason'] = event['reason']
    return rec


def _lock(fd: int, deadline: float) -> bool:
    try:
        import fcntl
    except ImportError:  # Windows: rely on O_APPEND alone
        return False
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.005)
        except OSError:
            return False


def append_record(path: Path | str, record: dict) -> None:
    """Append one JSON line atomically: one write on an O_APPEND descriptor under an advisory lock."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = (json.dumps(record, ensure_ascii=False, separators=(',', ':'), default=str) + '\n').encode('utf-8')
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        locked = _lock(fd, time.monotonic() + LOCK_WAIT_SECONDS)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
        finally:
            if locked:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def content_enabled(flag: bool, env=None) -> bool:
    env = os.environ if env is None else env
    return flag or (env.get(CONTENT_ENV) or '').strip().lower() in ('1', 'true', 'yes', 'on')


def handle(raw: bytes, *, log_dir=None, with_content: bool = False) -> Path | None:
    """Parse one hook input and append its record. Raises ValueError for input it cannot record."""
    try:
        event = json.loads(raw.decode('utf-8'))
    except (UnicodeDecodeError, ValueError) as exc:
        raise ValueError(f'hook input is not JSON ({exc.__class__.__name__})') from None
    if not isinstance(event, dict):
        raise ValueError('hook input is not a JSON object')
    session_id = event.get('session_id')
    if not isinstance(session_id, str) or not session_id.strip():
        raise ValueError('hook input has no session_id')
    path = session_log_path(session_id, log_dir)
    append_record(path, record_for(event, with_content=with_content))
    return path


def _read_stdin(stream) -> bytes:
    data = stream.read(MAX_STDIN_BYTES + 1)
    if len(data) > MAX_STDIN_BYTES:
        raise ValueError(f'hook input is larger than {MAX_STDIN_BYTES} bytes')
    return data


def _alarm(seconds: int):
    try:
        import signal
        if not hasattr(signal, 'SIGALRM'):
            return None

        def expired(signum, frame):
            raise HookTimeout()
        previous = signal.signal(signal.SIGALRM, expired)
        signal.alarm(seconds)
        return previous
    except (ValueError, OSError):  # not the main thread
        return None


def _clear_alarm(previous) -> None:
    if previous is None:
        return
    import signal
    signal.alarm(0)
    signal.signal(signal.SIGALRM, previous)


def run_hook(stdin=None, *, log_dir=None, with_content: bool = False, time_limit: int = HOOK_TIME_LIMIT_SECONDS,
             stderr=None) -> int:
    """Hook entry point. Always returns 0; problems go to stderr so the session is never blocked."""
    stderr = sys.stderr if stderr is None else stderr
    previous = _alarm(time_limit)
    try:
        stream = stdin if stdin is not None else sys.stdin.buffer
        raw = _read_stdin(stream)
        if isinstance(raw, str):
            raw = raw.encode('utf-8')
        handle(raw, log_dir=log_dir, with_content=content_enabled(with_content))
    except HookTimeout:
        _note(stderr, f'gave up after {time_limit}s; this event was not recorded')
    except Exception as exc:  # noqa: BLE001 - the hook must never fail the session
        _note(stderr, f'{exc.__class__.__name__}: {exc}; this event was not recorded')
    finally:
        _clear_alarm(previous)
    return 0


def _note(stderr, message: str) -> None:
    try:
        print(f'agent-tracer evidence hook: {message}', file=stderr)
    except Exception:  # noqa: BLE001
        pass


def read_log(path: Path | str) -> tuple[list[dict], int]:
    """(records in file order, number of lines that were not JSON objects)."""
    records, skipped = [], 0
    with open(path, 'rb') as handle:
        for raw in handle:
            if not raw.strip():
                continue
            try:
                obj = json.loads(raw)
            except ValueError:
                skipped += 1
                continue
            if isinstance(obj, dict) and isinstance(obj.get('event'), str):
                records.append(obj)
            else:
                skipped += 1
    return records, skipped


def hook_settings(command: str = 'agent-tracer evidence hook', timeout: int = 10) -> dict:
    """The settings.json ``hooks`` block that runs the recorder on every event it reads."""
    def entry(matcher=None, seconds=timeout):
        group = {'hooks': [{'type': 'command', 'command': command, 'timeout': seconds}]}
        if matcher is not None:
            group = {'matcher': matcher, **group}
        return [group]
    return {'hooks': {
        'SessionStart': entry(),
        'UserPromptSubmit': entry(),
        'PreToolUse': entry('*'),
        'PostToolUse': entry('*'),
        'PostToolUseFailure': entry('*'),
        'PermissionDenied': entry('*'),
        'Stop': entry(),
        'SubagentStop': entry(),
        'SessionEnd': entry(seconds=5),
    }}
