"""SQLite session snapshots; one server worker, durable commits before publication."""
import json
import sqlite3
from pathlib import Path
from threading import RLock


class SQLiteStore:
    def __init__(self, path):
        if str(path) != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA secure_delete=ON')
        self.db.execute('CREATE TABLE IF NOT EXISTS sessions (id TEXT PRIMARY KEY, body TEXT NOT NULL)')
        self.db.commit()

    def save(self, session):
        try:
            self.save_many([session])
        except TypeError:  # a datetime, set, Path, bytes, Decimal, tuple key ...: store it as text
            self.save_many([self._jsonable_session(session)])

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

    @staticmethod
    def _jsonable_session(session):
        """A view of ``session`` that json.dumps accepts, for save() when a value has no JSON type.

        Such values become text the way TelemetryClient sends them: bytes as UTF-8 (bad bytes as
        U+FFFD), a set as a list sorted by repr, anything else as str(); a non-JSON dict key
        becomes str(key). That text is redacted, since the tracer redacted the payload before it
        was text. Events, metadata and breakpoints are the tracer's own copies, so they change in
        place: the live session and WebSocket subscribers then hold exactly what was stored.
        ``state`` is the agent's working dict, so it is converted on a copy and left alone."""
        from types import SimpleNamespace
        from .redact import REDACTED, configured_mode, is_secret_field, redact_text
        try:
            mode = configured_mode()
        except ValueError:
            mode = 'secrets'

        def text(value, key=None):
            out = value.decode('utf-8', 'replace') if isinstance(value, (bytes, bytearray)) else str(value)
            if mode != 'off' and out and is_secret_field(key):
                return REDACTED.format('field')
            return redact_text(out, mode)[0]

        def walk(value, inplace, memo, key=None):
            if value is None or isinstance(value, (str, int, float)):
                return value
            if id(value) in memo:  # shared or circular: a cycle still fails in json.dumps, as before
                return memo[id(value)]
            if isinstance(value, dict):
                out = memo[id(value)] = value if inplace else {}
                items = [(k if k is None or isinstance(k, (str, int, float)) else text(k), walk(v, inplace, memo, k))
                         for k, v in value.items()]
                out.clear()
                out.update(items)
                return out
            if isinstance(value, (list, tuple)):
                out = memo[id(value)] = value if inplace and isinstance(value, list) else []
                out[:] = [walk(item, inplace, memo) for item in value]
                return out
            if isinstance(value, (set, frozenset)):
                return [text(item) if isinstance(item, str) else walk(item, inplace, memo)
                        for item in sorted(value, key=repr)]
            return text(value, key)

        view = SimpleNamespace(**vars(session))
        memo = {}
        for k in ('events', 'breakpoints', 'metadata'):
            setattr(session, k, walk(getattr(session, k), True, memo))
            setattr(view, k, getattr(session, k))
        view.state = walk(session.state, False, {})
        return view

    def delete(self, session_ids):
        with self.lock, self.db:
            self.db.executemany('DELETE FROM sessions WHERE id = ?', ((sid,) for sid in session_ids))

    def close(self):
        self.db.close()
