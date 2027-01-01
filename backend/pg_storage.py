"""SQL trace stores on the shared schema (backend/sql_schema.py): Postgres for team mode.

``AGENT_TRACER_DB=postgresql://user@host/db`` selects these stores (see backend/storage.open_store).
They keep the same contract as the SQLite stores (SQLiteStore, SQLiteLabels, SQLiteLedger),
with one difference in how sessions are written: events go to their own table and are
appended, so the per-event cost stays flat instead of rewriting the whole session body.

psycopg 3 is an optional extra (``pip install 'agent-tracer[postgres]'``) and is imported
only when a Postgres URL is used. The same store classes also run on SQLite through
:class:`SQLiteConnector`; the test suite uses that to cover this code path without a server.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import RLock

from .sql_schema import EVENTS, LABELS, LEDGER, POSTGRES, SESSIONS, SQLITE, migrate

SESSION_FIELDS = ('id', 'status', 'events', 'breakpoints', 'seq', 'state', 'metadata', 'recorded_at')
HEADER_FIELDS = tuple(f for f in SESSION_FIELDS if f != 'events')
_INT64 = 2 ** 63


class MissingDriver(RuntimeError):
    """A Postgres URL was given but psycopg 3 is not installed."""


class StorageUnavailable(RuntimeError):
    """The database could not be reached or prepared."""


def redact_url(url: str) -> str:
    """The URL with any password removed, for logs and error messages."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
    try:
        parts = urlsplit(url)
    except ValueError:
        return '<unparseable database URL>'
    netloc = parts.netloc
    if '@' in netloc:
        userinfo, host = netloc.rsplit('@', 1)
        if ':' in userinfo:
            userinfo = userinfo.split(':', 1)[0] + ':***'
        netloc = f'{userinfo}@{host}'
    query = parts.query
    if query:
        pairs = parse_qsl(query, keep_blank_values=True)
        query = urlencode([(k, '***' if k.lower() == 'password' else v) for k, v in pairs])
    return urlunsplit((parts.scheme, netloc, parts.path, query, parts.fragment))


def _driver():
    try:
        import psycopg
        from psycopg_pool import ConnectionPool
    except ImportError as exc:
        raise MissingDriver(
            'AGENT_TRACER_DB is a Postgres URL, but the Postgres driver is not installed. '
            "Install it with: pip install 'agent-tracer[postgres]'  (psycopg 3 and psycopg-pool), "
            'or point AGENT_TRACER_DB at a SQLite file.') from exc
    return psycopg, ConnectionPool


def _env_number(name, default, cast=int):
    raw = os.environ.get(name)
    if raw is None or raw == '':
        return default
    try:
        value = cast(raw)
    except ValueError:
        raise ValueError(f'{name} must be a number, got {raw!r}') from None
    if value <= 0:
        raise ValueError(f'{name} must be positive, got {raw!r}')
    return value


class SQLiteConnector:
    """The shared schema in a SQLite file. Used by the tests; SQLite users keep SQLiteStore."""

    dialect = SQLITE

    def __init__(self, path):
        if str(path) != ':memory:':
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = RLock()
        self.db = sqlite3.connect(str(path), check_same_thread=False, isolation_level=None)
        if str(path) != ':memory:':
            self.db.execute('PRAGMA journal_mode=WAL')
        self.db.execute('PRAGMA foreign_keys=ON')
        self.db.execute('PRAGMA secure_delete=ON')
        with self.transaction() as cur:
            migrate(cur, SQLITE)

    @contextmanager
    def transaction(self):
        with self.lock:
            cur = self.db.cursor()
            cur.execute('BEGIN IMMEDIATE')
            try:
                yield cur
            except BaseException:
                cur.execute('ROLLBACK')
                raise
            else:
                cur.execute('COMMIT')
            finally:
                cur.close()

    def close(self):
        self.db.close()


class PostgresConnector:
    """A small psycopg_pool pool; schema migrations run once on a direct connection first.

    The server is one process whose tracer serializes writes, so a few connections cover
    the session, label and ledger stores plus concurrent reads. Tune with
    AGENT_TRACER_PG_POOL_MIN (default 1), AGENT_TRACER_PG_POOL_MAX (default 5) and
    AGENT_TRACER_PG_TIMEOUT (seconds to wait for a connection, default 30).
    """

    dialect = POSTGRES

    def __init__(self, url):
        psycopg, ConnectionPool = _driver()
        self.url = url
        min_size = _env_number('AGENT_TRACER_PG_POOL_MIN', 1)
        max_size = max(min_size, _env_number('AGENT_TRACER_PG_POOL_MAX', 5))
        timeout = _env_number('AGENT_TRACER_PG_TIMEOUT', 30.0, float)
        try:
            with psycopg.connect(url, connect_timeout=max(1, int(timeout)),
                                 application_name='agent-tracer') as conn:
                with conn.transaction(), conn.cursor() as cur:
                    migrate(cur, POSTGRES)
        except psycopg.Error as exc:
            raise StorageUnavailable(f'could not prepare Postgres at {redact_url(url)}: {exc}') from exc
        self.pool = ConnectionPool(url, min_size=min_size, max_size=max_size, timeout=timeout,
                                   name='agent-tracer', open=True,
                                   kwargs={'application_name': 'agent-tracer'})

    @contextmanager
    def transaction(self):
        # pool.connection() commits when the block ends and rolls back if it raises.
        with self.pool.connection() as conn:
            with conn.cursor() as cur:
                yield cur

    def close(self):
        self.pool.close()


_shared: dict[str, list] = {}
_shared_lock = RLock()


def acquire_postgres(url) -> PostgresConnector:
    """One pool per URL, shared by the session, label and ledger stores of a process."""
    with _shared_lock:
        entry = _shared.get(url)
        if entry is None:
            entry = _shared[url] = [PostgresConnector(url), 0]
        entry[1] += 1
        return entry[0]


def release_postgres(connector) -> None:
    with _shared_lock:
        entry = _shared.get(connector.url)
        if entry is None or entry[0] is not connector:
            connector.close()
            return
        entry[1] -= 1
        if entry[1] <= 0:
            del _shared[connector.url]
            connector.close()


def _text(value):
    if isinstance(value, str):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return None


def _event_columns(event):
    """Indexed copies of a few event fields; the JSON body stays the source of truth."""
    if not isinstance(event, dict):
        return None, None, None, None, None, None
    seq, ts = event.get('seq'), event.get('ts')
    seq = seq if type(seq) is int and -_INT64 <= seq < _INT64 else None
    ts = float(ts) if type(ts) in (int, float) and math.isfinite(ts) and abs(ts) < 1e300 else None
    return (seq, ts, _text(event.get('kind')), _text(event.get('name')),
            _text(event.get('call_id')), _text(event.get('parent_call_id')))


class SQLSessionStore:
    """Session snapshots: a header row per session plus one row per event.

    Events are append-only in the tracer, so a save writes only the events added since the
    last save of that same event list. A session replaced by a new object (an import with an
    existing id) or a list that shrank is rewritten in full. Loading remembers what is on disk,
    so a restart does not rewrite every session.
    """

    def __init__(self, connector, release=None):
        self.connector = connector
        self.dialect = d = connector.dialect
        self._release = release
        self.lock = RLock()
        self._written: dict[str, tuple[list, int]] = {}
        self.rows_written = 0  # event rows inserted by this store; benchmarks and tests read it
        self._upsert = d.upsert(SESSIONS, ('id', 'ord', 'status', 'recorded_at', 'event_count', 'header'), 'id',
                                {'ord': d.next_order(SESSIONS)})
        self._insert_event = d.sql(f'INSERT INTO {EVENTS} (session_id, pos, seq, ts, kind, name, call_id, '
                                   'parent_call_id, body) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)')
        self._clear_events = d.sql(f'DELETE FROM {EVENTS} WHERE session_id = ?')
        self._delete_session = d.sql(f'DELETE FROM {SESSIONS} WHERE id = ?')

    def save(self, session):
        self.save_many([session])

    def save_many(self, sessions):
        latest = {}
        for s in sessions:  # a repeated id keeps its last version, written last (like INSERT OR REPLACE)
            latest.pop(s.id, None)
            latest[s.id] = s
        with self.lock:
            plans = []
            for s in latest.values():
                header = json.dumps({k: getattr(s, k) for k in HEADER_FIELDS}, allow_nan=False)
                events = s.events
                done = self._written.get(s.id)
                start = done[1] if done and done[0] is events and done[1] <= len(events) else 0
                rows = [(s.id, start + i, *_event_columns(e), json.dumps(e, allow_nan=False))
                        for i, e in enumerate(events[start:])]
                recorded_at = s.recorded_at if type(s.recorded_at) in (int, float) else None
                plans.append((s.id, events, start, rows, (s.id, str(s.status), recorded_at, len(events), header)))
            # Every body is serialized before the first write, so a NaN or an unencodable value fails cleanly.
            with self.connector.transaction() as cur:
                for sid, _events, start, rows, head in plans:
                    cur.execute(self._upsert, head)
                    if start == 0:
                        cur.execute(self._clear_events, (sid,))
                    if rows:
                        cur.executemany(self._insert_event, rows)
            for sid, events, start, rows, _head in plans:
                self._written[sid] = (events, start + len(rows))
                self.rows_written += len(rows)

    def load(self):
        with self.lock:
            with self.connector.transaction() as cur:
                cur.execute(f'SELECT id, header, event_count FROM {SESSIONS} ORDER BY ord')
                heads = cur.fetchall()
                cur.execute(f'SELECT session_id, body FROM {EVENTS} ORDER BY session_id, pos')
                events: dict[str, list] = {}
                for sid, body in cur:
                    events.setdefault(sid, []).append(json.loads(body))
            bodies = []
            for sid, header, count in heads:
                head = json.loads(header)
                items = events.get(sid, [])
                body = {k: (items if k == 'events' else head.get(k)) for k in SESSION_FIELDS}
                body['id'] = sid
                for k, v in head.items():
                    body.setdefault(k, v)
                bodies.append(body)
                if len(items) == count:
                    self._written[sid] = (items, count)
                else:
                    self._written.pop(sid, None)
            return bodies

    def delete(self, session_ids):
        ids = [(sid,) for sid in session_ids]
        with self.lock:
            with self.connector.transaction() as cur:
                if ids:
                    cur.executemany(self._clear_events, ids)
                    cur.executemany(self._delete_session, ids)
            for (sid,) in ids:
                self._written.pop(sid, None)

    def close(self):
        with self.lock:
            self._written.clear()
        (self._release or (lambda c: c.close()))(self.connector)


class SQLLabels:
    """Same contract as labels.SQLiteLabels."""

    def __init__(self, connector, release=None):
        self.connector = connector
        d = connector.dialect
        self._release = release
        self._add = d.sql(f'INSERT INTO {LABELS} (id, session_id, body) VALUES (?, ?, ?)')
        self._by_session = d.sql(f'SELECT body FROM {LABELS} WHERE session_id = ? ORDER BY ord')
        self._delete = d.sql(f'DELETE FROM {LABELS} WHERE id = ? AND session_id = ?')
        self._delete_session = d.sql(f'DELETE FROM {LABELS} WHERE session_id = ?')

    def add(self, label: dict) -> dict:
        with self.connector.transaction() as cur:
            cur.execute(self._add, (label['id'], label['session_id'], json.dumps(label)))
        return label

    def list(self, session_id=None, name=None) -> list[dict]:
        with self.connector.transaction() as cur:
            if session_id is None:
                cur.execute(f'SELECT body FROM {LABELS} ORDER BY ord')
            else:
                cur.execute(self._by_session, (session_id,))
            labels = [json.loads(r[0]) for r in cur.fetchall()]
        return [lab for lab in labels if name is None or lab['name'] == name]

    def delete(self, session_id, label_id) -> bool:
        with self.connector.transaction() as cur:
            cur.execute(self._delete, (label_id, session_id))
            return cur.rowcount > 0

    def delete_orphans(self, live_session_ids) -> int:
        live = set(live_session_ids)
        removed = 0
        with self.connector.transaction() as cur:
            cur.execute(f'SELECT DISTINCT session_id FROM {LABELS}')
            gone = [r[0] for r in cur.fetchall() if r[0] not in live]
            for sid in gone:
                cur.execute(self._delete_session, (sid,))
                removed += cur.rowcount
        return removed

    def close(self):
        (self._release or (lambda c: c.close()))(self.connector)


class SQLLedger:
    """Same contract as advisor.ledger.SQLiteLedger: re-adding an id moves it to the end."""

    def __init__(self, connector, release=None):
        self.connector = connector
        d = connector.dialect
        self._release = release
        self._insert = d.sql(f'INSERT INTO {LEDGER} (id, body) VALUES (?, ?)')
        self._delete = d.sql(f'DELETE FROM {LEDGER} WHERE id = ?')

    def list(self):
        with self.connector.transaction() as cur:
            cur.execute(f'SELECT body FROM {LEDGER} ORDER BY ord')
            return [json.loads(r[0]) for r in cur.fetchall()]

    def add(self, entry):
        with self.connector.transaction() as cur:
            cur.execute(self._delete, (entry['id'],))
            cur.execute(self._insert, (entry['id'], json.dumps(entry)))
        return entry

    def delete(self, entry_id):
        with self.connector.transaction() as cur:
            cur.execute(self._delete, (entry_id,))
            return cur.rowcount > 0

    def close(self):
        (self._release or (lambda c: c.close()))(self.connector)


class PostgresStore(SQLSessionStore):
    def __init__(self, url):
        super().__init__(acquire_postgres(url), release_postgres)


class PostgresLabels(SQLLabels):
    def __init__(self, url):
        super().__init__(acquire_postgres(url), release_postgres)


class PostgresLedger(SQLLedger):
    def __init__(self, url):
        super().__init__(acquire_postgres(url), release_postgres)
