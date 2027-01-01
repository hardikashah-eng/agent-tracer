"""SQLite session snapshots; one server worker, durable commits before publication."""
import json
import math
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
        self.save_many([session])

    @staticmethod
    def _finite(value, seen=None):
        """Replace non-finite floats with None, editing dicts and lists in place (tuples become lists).
        A non-finite float dict key becomes the text JSON would have used ('NaN', 'Infinity')."""
        if isinstance(value, float):
            return value if math.isfinite(value) else None
        if not isinstance(value, (dict, list, tuple)):
            return value
        seen = set() if seen is None else seen
        if id(value) in seen:  # a cycle: leave it, json.dumps reports it as before
            return value
        seen.add(id(value))
        if isinstance(value, tuple):
            return [SQLiteStore._finite(item, seen) for item in value]
        if isinstance(value, list):
            value[:] = [SQLiteStore._finite(item, seen) for item in value]
            return value
        items = [(json.dumps(key) if isinstance(key, float) and not math.isfinite(key) else key,
                  SQLiteStore._finite(item, seen)) for key, item in value.items()]
        value.clear()
        value.update(items)
        return value

    @staticmethod
    def _body(session, fields):
        """JSON for one session. NaN and +/-Infinity are not JSON (strict parsers, the browser and
        the API's own responses reject them), so a payload holding one is stored with null in its
        place, as JSON.stringify does, rather than refusing the event, the session or the batch.
        The session is changed in place too, so what the UI shows now matches what loads later."""
        try:
            return json.dumps({k: getattr(session, k) for k in fields}, allow_nan=False)
        except ValueError:
            for k in fields:
                setattr(session, k, SQLiteStore._finite(getattr(session, k)))
            return json.dumps({k: getattr(session, k) for k in fields}, allow_nan=False)

    def save_many(self, sessions):
        fields = ('id', 'status', 'events', 'breakpoints', 'seq', 'state', 'metadata', 'recorded_at')
        rows = [(session.id, self._body(session, fields))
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
