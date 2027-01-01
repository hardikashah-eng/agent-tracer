"""Read local coding-agent logs as agent-tracer sessions, with no code change.

Claude Code, Codex CLI, Gemini CLI (session recordings, `/chat save` checkpoints, headless
stream-json) and Cursor (CLI stream-json; the IDE's undocumented chat store on request).

    python -m backend.importers                      # ~/.claude/projects, ~/.codex/sessions, ~/.gemini/tmp
    python -m backend.importers ~/.claude/projects --since 7
    python -m backend.importers --cursor-ide         # also read Cursor's state.vscdb (read-only)

Files are only read. Re-running is cheap: a file whose size and modification time match the
already imported session is skipped, and a changed file replaces its session (stable IDs).
Payloads are redacted with the trace store's redaction mode before they are stored.
"""
import os
import sqlite3
import time
from pathlib import Path

from ..redact import configured_mode, redact_events, redact_value
from . import claude_code, codex, cursor, gemini
from .common import read_jsonl

# Line-oriented parsers, in sniffing order: the first whose looks_like() accepts a line wins.
PARSERS = {p.SOURCE: p for p in (claude_code, codex, gemini.session, gemini.stream, cursor.stream, gemini.checkpoint)}
# Parsers that read one file into many sessions (a database).
MULTI_PARSERS = {cursor.ide.SOURCE: cursor.ide}
SNIFF_LINES = 25


def default_paths(env=None):
    env = os.environ if env is None else env
    home = Path.home()
    claude = Path(env.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'projects'
    codex_home = Path(env.get('CODEX_HOME') or home / '.codex')
    gemini_home = Path(env.get('GEMINI_CLI_HOME') or home)
    # Gemini CLI keeps runtime state in ~/.gemini/tmp, or ~/.cache/.gemini/tmp under the macOS seatbelt sandbox.
    candidates = (claude, codex_home / 'sessions', codex_home / 'archived_sessions',
                  gemini_home / '.gemini' / 'tmp', gemini_home / '.cache' / '.gemini' / 'tmp')
    return [p for p in candidates if p.exists()]


def _document_parsers(file):
    """Single-document JSON parsers whose file-name prefix matches (`session-*.json`, `checkpoint-*.json`)."""
    return [p for p in PARSERS.values() if hasattr(p, 'looks_like_document')
            and any(file.name.startswith(prefix) for prefix in p.document_names)]


def detect(path):
    """Return the log format of a file, or None when it is not a supported agent log."""
    path = Path(path)
    if path.suffix == '.json':
        candidates = _document_parsers(path)
        if not candidates:
            return None
        try:
            doc = gemini.read_document(path)
        except (OSError, ValueError, RecursionError):
            return None
        return next((p.SOURCE for p in candidates if p.looks_like_document(doc)), None)
    if path.suffix == '.vscdb':
        return next((s for s, p in MULTI_PARSERS.items() if p.looks_like_db(path)), None)
    try:
        for number, obj in read_jsonl(path):
            if number is None or number > SNIFF_LINES:
                break
            for source, parser in PARSERS.items():
                if parser.looks_like(obj):
                    return source
    except OSError:
        return None
    return None


def _candidates(root):
    if root.is_file():
        return [root]
    if not root.is_dir():
        return []
    files = set(root.rglob('*.jsonl')) | set(root.rglob('state.vscdb'))
    files |= {f for f in root.rglob('*.json') if f.name.startswith(('session-', 'checkpoint-'))}
    return sorted(files)


def discover(paths, *, since=None, now=None):
    """Yield (source, file) for supported logs under the given files or directories."""
    cutoff = None if since is None else (time.time() if now is None else now) - since * 86400
    seen = set()
    for root in paths:
        for file in _candidates(Path(root).expanduser()):
            try:
                resolved, stat = file.resolve(), file.stat()
            except OSError:
                continue
            if resolved in seen or (cutoff is not None and stat.st_mtime < cutoff):
                continue
            seen.add(resolved)
            source = detect(file)
            if source:
                yield source, file


def fingerprint(file):
    stat = file.stat()
    return f'{stat.st_size}:{stat.st_mtime_ns}'


def parse_file(source, file):
    session = PARSERS[source].parse(file)
    if session is not None:
        session['metadata']['source_fingerprint'] = fingerprint(file)
    return session


def redact_session(session, mode):
    """Mask secrets in event payloads, error messages and metadata before anything is stored."""
    events, count = redact_events(session['events'], mode)
    for i, event in enumerate(events):
        if isinstance(event.get('error'), dict):
            error, n = redact_value(event['error'], mode)
            if n:
                events[i] = dict(event, error=error, redacted=event.get('redacted', 0) + n)
                count += n
    meta = dict(session['metadata'])
    keep = meta.pop('source_fingerprint', None)  # digits only; must survive strict mode unchanged
    metadata, n = redact_value(meta, mode)
    if keep is not None:
        metadata['source_fingerprint'] = keep
    return dict(session, events=events, metadata=metadata), count + n


def _sessions(source, file, stats):
    """Yield parsed sessions for one file; count empty, unsupported and unreadable ones."""
    if source in MULTI_PARSERS:
        try:
            for kind, item in MULTI_PARSERS[source].parse_all(file):
                if kind == 'session':
                    yield item
                else:
                    stats[kind] += 1
        except (OSError, ValueError, RecursionError, sqlite3.Error):
            stats['failed'] += 1
        return
    try:
        session = parse_file(source, file)
    except (OSError, ValueError, RecursionError):
        stats['failed'] += 1
        return
    if session is None:
        stats['empty'] += 1
        return
    yield session


def import_paths(paths, tracer, *, since=None, limit=None, dry_run=False):
    """Import every supported log; return counts and the imported session summaries."""
    stats = {'imported': 0, 'unchanged': 0, 'empty': 0, 'failed': 0, 'unsupported': 0, 'redacted': 0, 'sessions': []}
    mode = getattr(tracer, 'redaction', None) or configured_mode()
    batch = []
    for source, file in discover(paths, since=since):
        for session in _sessions(source, file, stats):
            if limit is not None and len(batch) >= limit:
                break
            existing = tracer.get(session['id'])
            if existing is not None and existing.metadata.get('source_fingerprint') == session['metadata']['source_fingerprint']:
                stats['unchanged'] += 1
                continue
            session, redacted = redact_session(session, mode)
            stats['redacted'] += redacted
            batch.append(session)
            stats['sessions'].append({'id': session['id'], 'source': session['metadata'].get('source', source),
                                      'path': str(file), 'events': len(session['events']), 'status': session['status'],
                                      'title': session['metadata'].get('title', '')})
        if limit is not None and len(batch) >= limit:
            break
    if batch and not dry_run:
        tracer.import_recorded(batch)
    stats['imported'] = len(batch)
    return stats
