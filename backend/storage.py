"""SQLite session snapshots; one server worker, durable commits before publication.

SQLite is the default trace store. ``AGENT_TRACER_DB=postgresql://...`` selects the Postgres
stores in backend/pg_storage.py instead; use :func:`open_store`, :func:`open_labels` and
:func:`open_ledger` to get whichever one the target names.
"""
import json
import sqlite3
from pathlib import Path
from threading import RLock

POSTGRES_SCHEMES = ('postgresql://', 'postgres://')


def is_postgres_url(target) -> bool:
    return isinstance(target, str) and target[:13].lower().startswith(POSTGRES_SCHEMES)


def describe_target(target) -> str:
    """The store location for messages: a SQLite path, or a Postgres URL without its password."""
    if is_postgres_url(target):
        from .pg_storage import redact_url
        return redact_url(target)
    return str(target)


class SQLiteStore:
    def __init__(self, path):
        if is_postgres_url(str(path)):
            raise ValueError(f'{describe_target(str(path))} is a Postgres URL; open it with backend.storage.open_store')
        if str(path) != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        self.db.commit()

    def save(self, session):
        self.save_many([session])

    def save_many(self, sessions):
        fields = ('id', 'status', 'events', 'breakpoints', 'seq', 'state', 'metadata', 'recorded_at')
        rows = [(session.id, json.dumps({k: getattr(session, k) for k in fields}, allow_nan=False))
                for session in sessions]
        with self.lock, self.db:
            # Upsert in place: INSERT OR REPLACE deletes the row and gives it a new rowid, so an
            # updated session would move after newer ones and load() would return last-write order.
            self.db.executemany('INSERT INTO sessions (id, body) VALUES (?, ?) '
                                'ON CONFLICT(id) DO UPDATE SET body = excluded.body', rows)

    def load(self):
        with self.lock:
            return [json.loads(row[0]) for row in self.db.execute('SELECT body FROM sessions ORDER BY rowid')]

    def delete(self, session_ids):
        with self.lock, self.db:
            self.db.executemany('DELETE FROM sessions WHERE id = ?', ((sid,) for sid in session_ids))

    def close(self):
        self.db.close()


def open_store(target):
    """Session store for AGENT_TRACER_DB: SQLite by default, Postgres for a postgresql:// URL."""
    if is_postgres_url(str(target)):
        from .pg_storage import PostgresStore
        return PostgresStore(str(target))
    return SQLiteStore(target)


def open_labels(target):
    if is_postgres_url(str(target)):
        from .pg_storage import PostgresLabels
        return PostgresLabels(str(target))
    from .labels import SQLiteLabels
    return SQLiteLabels(target)


def open_ledger(target):
    if is_postgres_url(str(target)):
        from .pg_storage import PostgresLedger
        return PostgresLedger(str(target))
    from .advisor.ledger import SQLiteLedger
    return SQLiteLedger(target)
