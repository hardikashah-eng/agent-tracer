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
        self.save_many([session])

    def save_many(self, sessions):
        fields = ('id', 'status', 'events', 'breakpoints', 'seq', 'state', 'metadata', 'recorded_at')
        rows = [(session.id, json.dumps({k: getattr(session, k) for k in fields}, allow_nan=False))
                for session in sessions]
        with self.lock, self.db:
            self.db.executemany('INSERT OR REPLACE INTO sessions VALUES (?, ?)', rows)

    def load(self):
        with self.lock:
            return [json.loads(row[0]) for row in self.db.execute('SELECT body FROM sessions ORDER BY rowid')]

    def delete(self, session_ids):
        with self.lock, self.db:
            self.db.executemany('DELETE FROM sessions WHERE id = ?', ((sid,) for sid in session_ids))

    def close(self):
        self.db.close()
