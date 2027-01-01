"""Checks a --db path before a read-only CLI opens it.

SQLiteStore creates the file and its parent directories when they are missing, which is right for the
server but wrong for the report and gate CLIs (usage, safety, perf, advisor, otlp_export): a mistyped
``--db`` made a fresh empty database and the CLI reported on zero sessions. Call
:func:`require_trace_db` first; it reads at most 16 bytes and never creates or changes anything.
"""
from __future__ import annotations

from pathlib import Path

SQLITE_HEADER = b'SQLite format 3\x00'


def require_trace_db(path) -> None:
    """Raise ValueError unless ``path`` is ``:memory:`` or an existing SQLite database file."""
    if str(path) == ':memory:':
        return
    p = Path(path)
    if not p.exists():
        raise ValueError(f'trace database not found: {path}')
    if not p.is_file():
        raise ValueError(f'trace database is not a file: {path}')
    try:
        with p.open('rb') as fh:
            header = fh.read(len(SQLITE_HEADER))
    except OSError as exc:
        raise ValueError(f'cannot read trace database {path}: {exc.strerror or exc}') from exc
    if header != SQLITE_HEADER:
        raise ValueError(f'not a SQLite trace database: {path}')
