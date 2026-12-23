"""Read local coding-agent logs (Claude Code, Codex CLI) as agent-tracer sessions, with no code change.

    python -m backend.importers                      # ~/.claude/projects and ~/.codex/sessions
    python -m backend.importers ~/.claude/projects --since 7

Files are only read. Re-running is cheap: a file whose size and modification time match the
already imported session is skipped, and a changed file replaces its session (stable IDs).
"""
import logging
import os
import time
from pathlib import Path

from . import claude_code, codex
from .common import read_jsonl

PARSERS = {claude_code.SOURCE: claude_code, codex.SOURCE: codex}
SNIFF_LINES = 25
log = logging.getLogger(__name__)


def default_paths(env=None):
    env = os.environ if env is None else env
    home = Path.home()
    claude = Path(env.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'projects'
    codex_home = Path(env.get('CODEX_HOME') or home / '.codex')
    return [p for p in (claude, codex_home / 'sessions', codex_home / 'archived_sessions') if p.exists()]


def detect(path):
    """Return the log format of a .jsonl file, or None when it is not a supported agent log."""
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


def discover(paths, *, since=None, now=None):
    """Yield (source, file) for supported logs under the given files or directories."""
    cutoff = None if since is None else (time.time() if now is None else now) - since * 86400
    seen = set()
    for root in paths:
        root = Path(root).expanduser()
        files = [root] if root.is_file() else sorted(root.rglob('*.jsonl')) if root.is_dir() else []
        for file in files:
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


class MalformedLog(ValueError):
    """A log the parser could not read: valid JSON lines with types the format never uses."""


def parse_file(source, file):
    """Parse one log. A parser error the log's content causes is raised as MalformedLog (a
    ValueError), so a caller that skips unreadable files skips this one too."""
    try:
        session = PARSERS[source].parse(file)
    except (OSError, ValueError, RecursionError, MemoryError):
        raise
    except Exception as exc:  # e.g. a dict where an id string belongs: TypeError (unhashable), AttributeError
        log.warning('skipping %s: unexpected %s in a %s log: %s', file, type(exc).__name__, source, exc)
        raise MalformedLog(f'{file}: {type(exc).__name__}: {exc}') from exc
    if session is not None:
        session['metadata']['source_fingerprint'] = fingerprint(file)
    return session


def import_paths(paths, tracer, *, since=None, limit=None, dry_run=False):
    """Import every supported log; return counts and the imported session summaries."""
    stats = {'imported': 0, 'unchanged': 0, 'empty': 0, 'failed': 0, 'sessions': []}
    batch = []
    for source, file in discover(paths, since=since):
        if limit is not None and stats['imported'] + len(batch) >= limit:
            break
        try:
            session = parse_file(source, file)
        except (OSError, ValueError, RecursionError):
            stats['failed'] += 1
            continue
        if session is None:
            stats['empty'] += 1
            continue
        existing = tracer.get(session['id'])
        if existing is not None and existing.metadata.get('source_fingerprint') == session['metadata']['source_fingerprint']:
            stats['unchanged'] += 1
            continue
        batch.append(session)
        stats['sessions'].append({'id': session['id'], 'source': source, 'path': str(file),
                                  'events': len(session['events']), 'status': session['status'],
                                  'title': session['metadata'].get('title', '')})
    if batch and not dry_run:
        tracer.import_recorded(batch)
    stats['imported'] = len(batch)
    return stats
