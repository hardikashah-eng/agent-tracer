"""Storage contract, run on every backend.

* ``sqlite``: the default SQLiteStore / SQLiteLabels / SQLiteLedger (always).
* ``sql-schema``: the Postgres store classes on SQLite through the shared schema (always), so the
  incremental-append, ordering and migration code runs without a Postgres server.
* ``postgres``: the real thing, when AGENT_TRACER_TEST_PG holds a postgresql:// URL. Each test gets
  its own schema, dropped afterwards.
"""
import json
import math
import os
import sys
import uuid
from types import SimpleNamespace

import pytest

from backend import storage
from backend.advisor.ledger import SQLiteLedger
from backend.labels import SQLiteLabels
from backend.pg_storage import (MissingDriver, SQLiteConnector, SQLLabels, SQLLedger, SQLSessionStore,
                                redact_url)
from backend.sql_schema import POSTGRES, SCHEMA_TABLE, SQLITE, SchemaTooNew, migrate
from backend.tracer import Tracer

PG_URL = os.environ.get('AGENT_TRACER_TEST_PG')
BACKENDS = ['sqlite', 'sql-schema',
            pytest.param('postgres', marks=pytest.mark.skipif(not PG_URL, reason='set AGENT_TRACER_TEST_PG to run'))]


def _with_search_path(url, schema):
    return f"{url}{'&' if '?' in url else '?'}options=-csearch_path%3D{schema}"


class Backend:
    """Opens stores of one kind against one fresh database; reopening sees the same data."""

    def __init__(self, kind, tmp_path):
        self.kind = kind
        self.opened = []
        self.schema = None
        if kind == 'postgres':
            import psycopg
            self.schema = 't_' + uuid.uuid4().hex[:12]
            with psycopg.connect(PG_URL, autocommit=True) as conn:
                conn.execute(f'CREATE SCHEMA {self.schema}')
            self.target = _with_search_path(PG_URL, self.schema)
        else:
            self.target = str(tmp_path / 'traces.sqlite3')

    def _track(self, store):
        self.opened.append(store)
        return store

    def store(self):
        if self.kind == 'sql-schema':
            return self._track(SQLSessionStore(SQLiteConnector(self.target)))
        return self._track(storage.open_store(self.target))

    def labels(self):
        if self.kind == 'sql-schema':
            return self._track(SQLLabels(SQLiteConnector(self.target)))
        return self._track(storage.open_labels(self.target))

    def ledger(self):
        if self.kind == 'sql-schema':
            return self._track(SQLLedger(SQLiteConnector(self.target)))
        return self._track(storage.open_ledger(self.target))

    def close(self):
        for store in reversed(self.opened):
            try:
                store.close()
            except Exception:
                pass
        if self.schema:
            import psycopg
            with psycopg.connect(PG_URL, autocommit=True) as conn:
                conn.execute(f'DROP SCHEMA {self.schema} CASCADE')


@pytest.fixture(params=BACKENDS)
def backend(request, tmp_path):
    b = Backend(request.param, tmp_path)
    yield b
    b.close()


def session(sid=None, events=None, status='running', **extra):
    fields = dict(id=sid or uuid.uuid4().hex, status=status, events=list(events or []), breakpoints=[], seq=0,
                  state={}, metadata={}, recorded_at=1_700_000_000.5)
    fields.update(extra)
    fields['seq'] = fields['seq'] or len(fields['events'])
    return SimpleNamespace(**fields)


def event(seq, kind='tool.before', name='search', call_id=None, parent=None, payload=None):
    return {'seq': seq, 'ts': 1_700_000_000 + seq / 1000, 'kind': kind, 'name': name, 'call_id': call_id,
            'parent_call_id': parent, 'payload': payload or {}}


def body_of(s):
    return {k: getattr(s, k) for k in ('id', 'status', 'events', 'breakpoints', 'seq', 'state', 'metadata', 'recorded_at')}


# --- sessions -------------------------------------------------------------------------------------

def test_empty_store_loads_nothing(backend):
    assert backend.store().load() == []


def test_round_trip_and_reopen(backend):
    s = session(events=[event(1, call_id='c1'), event(2, 'tool.after', call_id='c1')],
                breakpoints=[{'kind': 'tool.*', 'name': '*', 'enabled': True}], state={'files': {'a.py': 'x'}},
                metadata={'agent': 'demo', 'nested': {'k': [1, 2.5, None, True]}})
    backend.store().save(s)
    assert backend.store().load() == [body_of(s)]


def test_save_updates_in_place_and_appends_events(backend):
    store = backend.store()
    s = session(events=[event(1)])
    store.save(s)
    s.events.append(event(2, 'tool.after'))
    s.seq, s.status, s.metadata = 2, 'completed', {'done': 'yes'}
    store.save(s)
    s.events.append(event(3, 'agent.completed'))
    s.seq = 3
    store.save(s)
    assert backend.store().load() == [body_of(s)]


def test_load_order_follows_last_save_like_insert_or_replace(backend):
    store = backend.store()
    a, b, c = session('a'), session('b'), session('c')
    store.save_many([a, b, c])
    a.status = 'completed'
    store.save(a)
    assert [x['id'] for x in backend.store().load()] == ['b', 'c', 'a']


def test_save_many_keeps_the_last_copy_of_a_repeated_id(backend):
    store = backend.store()
    first, second = session('x', events=[event(1)]), session('x', events=[event(1), event(2)], status='completed')
    store.save_many([first, session('y'), second])
    loaded = backend.store().load()
    assert [x['id'] for x in loaded] == ['y', 'x']
    assert loaded[1] == body_of(second)


def test_replacing_a_session_object_rewrites_its_events(backend):
    store = backend.store()
    store.save(session('r', events=[event(i) for i in range(1, 6)]))
    replacement = session('r', events=[event(9, 'agent.completed')], status='completed')
    store.save(replacement)
    assert backend.store().load() == [body_of(replacement)]


def test_shrunk_event_list_is_rewritten(backend):
    store = backend.store()
    s = session(events=[event(1), event(2), event(3)])
    store.save(s)
    s.events.pop()
    s.seq = 2
    store.save(s)
    assert backend.store().load()[0]['events'] == s.events


def test_nan_is_refused_and_nothing_is_written(backend):
    store = backend.store()
    good = session('good')
    store.save(good)
    with pytest.raises(ValueError):
        store.save_many([session('other'), session('bad', events=[event(1, payload={'x': math.nan})])])
    assert [x['id'] for x in backend.store().load()] == ['good']


def test_delete(backend):
    store = backend.store()
    store.save_many([session('a', events=[event(1)]), session('b', events=[event(1)]), session('c')])
    store.delete(['a', 'c', 'missing'])
    store.delete([])
    assert [x['id'] for x in backend.store().load()] == ['b']


def test_awkward_payloads_round_trip(backend):
    weird = {'nul': 'a\u0000b', 'emoji': '\U0001F600', 'quote': "it's \"x\"", 'big': 2 ** 70, 'neg': -0.0,
             'keys': {'Z': 1, 'a': 2, 'é': 3}, 'deep': [[[[{'x': 'y'}]]]], 'blob': 'x' * 200_000}
    s = session(events=[event(1, payload=weird), 'not-a-dict', {'seq': 'seven', 'ts': 'late', 'call_id': 5}],
                metadata={'Case': 'Sensitive', 'case': 'sensitive'})
    backend.store().save(s)
    loaded = backend.store().load()[0]
    assert loaded == body_of(s)
    assert list(loaded['events'][0]['payload']['keys']) == ['Z', 'a', 'é']  # key order kept (no JSONB)


def test_ids_are_case_sensitive(backend):
    store = backend.store()
    store.save_many([session('Abc'), session('abc')])
    store.delete(['ABC'])
    assert sorted(x['id'] for x in backend.store().load()) == ['Abc', 'abc']


def test_tracer_restart_marks_running_sessions_interrupted(backend):
    tracer = Tracer(backend.store(), redaction='off')
    live = tracer.create({'agent': 'demo'})
    for i in range(5):
        tracer.emit(live, 'tool.before', 'search', {'call_id': f'c{i}', 'q': i})
        tracer.emit(live, 'tool.after', 'search', {'call_id': f'c{i}', 'n': i})
    done = tracer.create()
    tracer.emit(done, 'agent.completed', 'demo')
    restored = Tracer(backend.store(), redaction='off')
    assert restored.get(live.id).status == 'interrupted'
    assert restored.get(done.id).status == 'completed'
    assert restored.get(live.id).events == live.events
    # The restart wrote the new status; a third start sees it.
    assert Tracer(backend.store(), redaction='off').get(live.id).status == 'interrupted'


def test_tracer_retention_deletes_from_store(backend):
    tracer = Tracer(backend.store(), redaction='off')
    old = tracer.create()
    tracer.emit(old, 'agent.completed', 'demo')
    old.recorded_at = 0
    tracer.persist(old)
    keep = tracer.create()
    tracer.retention_seconds = 3600
    assert tracer.prune() == [old.id]
    assert [x['id'] for x in backend.store().load()] == [keep.id]


# --- labels and ledger ----------------------------------------------------------------------------

def label(lid, sid, name='quality', value=True):
    return {'id': lid, 'session_id': sid, 'name': name, 'value': value, 'target': {'type': 'session'}}


def test_labels_contract(backend):
    labels = backend.labels()
    for lab in (label('1', 's1'), label('2', 's2', 'score', 0.5), label('3', 's1', 'score', 1)):
        labels.add(lab)
    again = backend.labels()
    assert [x['id'] for x in again.list()] == ['1', '2', '3']
    assert [x['id'] for x in again.list('s1')] == ['1', '3']
    assert [x['id'] for x in again.list(name='score')] == ['2', '3']
    assert again.delete('s2', '1') is False
    assert again.delete('s1', '1') is True
    assert again.delete_orphans(['s1']) == 1
    assert [x['id'] for x in backend.labels().list()] == ['3']
    with pytest.raises(Exception):
        again.add(label('3', 's1'))
    assert len(backend.labels().list()) == 1


def test_ledger_contract(backend):
    ledger = backend.ledger()
    ledger.add({'id': 'a', 'applied_at': 1})
    ledger.add({'id': 'b', 'applied_at': 2})
    ledger.add({'id': 'a', 'applied_at': 3})  # replace moves it to the end
    assert backend.ledger().list() == [{'id': 'b', 'applied_at': 2}, {'id': 'a', 'applied_at': 3}]
    assert ledger.delete('a') is True
    assert ledger.delete('a') is False
    assert [e['id'] for e in backend.ledger().list()] == ['b']


# --- SQL schema backends only ---------------------------------------------------------------------

@pytest.fixture(params=[p for p in BACKENDS if (p if isinstance(p, str) else p.values[0]) != 'sqlite'])
def sql_backend(request, tmp_path):
    b = Backend(request.param, tmp_path)
    yield b
    b.close()


def test_append_writes_only_new_events(sql_backend):
    store = sql_backend.store()
    s = session(events=[event(i) for i in range(1, 1001)])
    store.save(s)
    assert store.rows_written == 1000
    for i in range(1001, 1011):
        s.events.append(event(i))
        store.save(s)
    assert store.rows_written == 1010
    assert sql_backend.store().load()[0]['events'] == s.events


def test_restart_does_not_rewrite_events(sql_backend):
    tracer = Tracer(sql_backend.store(), redaction='off')
    s = tracer.create()
    for i in range(50):
        tracer.emit(s, 'llm.before', 'model', {'call_id': f'c{i}'})
    reopened = sql_backend.store()
    restored = Tracer(reopened, redaction='off')
    assert restored.get(s.id).status == 'interrupted'
    assert reopened.rows_written == 0
    restored.emit(restored.get(s.id), 'agent.completed', 'model')
    assert reopened.rows_written == 1


def test_span_tree_columns_are_indexed_copies(sql_backend):
    store = sql_backend.store()
    store.save(session('t', events=[event(1, call_id='root'), event(2, call_id='child', parent='root'),
                                    event(3, 'tool.after', call_id='child', parent='root')]))
    with store.connector.transaction() as cur:
        cur.execute(store.dialect.sql('SELECT pos, seq, call_id, parent_call_id FROM agent_tracer_events '
                                      'WHERE session_id = ? AND parent_call_id = ? ORDER BY pos'), ('t', 'root'))
        assert [tuple(r) for r in cur.fetchall()] == [(1, 2, 'child', 'root'), (2, 3, 'child', 'root')]


def test_migrations_are_idempotent_and_refuse_newer_schema(sql_backend):
    store = sql_backend.store()
    with store.connector.transaction() as cur:
        assert migrate(cur, store.dialect) == []
        cur.execute(store.dialect.sql(f'INSERT INTO {SCHEMA_TABLE} (version, name, applied_at) VALUES (?, ?, ?)'),
                    (999, 'from the future', 0.0))
    store.close()  # Postgres stores share one pool per URL; migrations run when a pool is created
    with pytest.raises(SchemaTooNew):
        sql_backend.store()


# --- selection, dialect and safety ----------------------------------------------------------------

def test_open_store_picks_by_target(tmp_path):
    assert isinstance(storage.open_store(':memory:'), storage.SQLiteStore)
    assert isinstance(storage.open_labels(':memory:'), SQLiteLabels)
    assert isinstance(storage.open_ledger(':memory:'), SQLiteLedger)
    assert storage.is_postgres_url('postgresql://u@h/db') and storage.is_postgres_url('POSTGRES://h/db')
    assert not storage.is_postgres_url(str(tmp_path / 'postgresql.sqlite3'))
    assert not storage.is_postgres_url(':memory:')


def test_missing_driver_error_names_the_extra(monkeypatch):
    monkeypatch.setitem(sys.modules, 'psycopg', None)
    with pytest.raises(MissingDriver, match=r"agent-tracer\[postgres\]"):
        storage.open_store('postgresql://tracer:secret@db.example/traces')


def test_sqlite_store_refuses_a_url_instead_of_making_directories(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ValueError, match='Postgres URL') as err:
        storage.SQLiteStore('postgresql://tracer:secret@db/traces')
    assert 'secret' not in str(err.value)
    assert list(tmp_path.iterdir()) == []


def test_urls_are_redacted():
    assert redact_url('postgresql://tracer:s3cret@db:5432/traces?sslmode=require') == \
        'postgresql://tracer:***@db:5432/traces?sslmode=require'
    assert 'hunter2' not in redact_url('postgres://db/traces?user=t&password=hunter2')
    assert storage.describe_target('data/x.sqlite3') == 'data/x.sqlite3'
    assert 's3cret' not in storage.describe_target('postgresql://t:s3cret@db/x')


def test_cli_keeps_a_postgres_url_and_makes_no_directory(tmp_path, monkeypatch):
    from backend.cli import configure_environment
    monkeypatch.chdir(tmp_path)
    url = 'postgresql://tracer@db.internal:5432/traces'
    env = {}
    assert configure_environment(SimpleNamespace(db=url), env) == url
    assert configure_environment(SimpleNamespace(db=None), {'AGENT_TRACER_DB': url}) == url
    assert list(tmp_path.iterdir()) == []


def test_dialects_render_the_differences():
    assert POSTGRES.sql('SELECT ? , ?') == 'SELECT %s , %s' and SQLITE.sql('SELECT ?') == 'SELECT ?'
    assert 'IDENTITY' in POSTGRES.autoincrement_pk('ord') and 'AUTOINCREMENT' in SQLITE.autoincrement_pk('ord')
    assert POSTGRES.next_order('t').startswith('nextval(') and 'MAX(ord)' in SQLITE.next_order('t')
    up = POSTGRES.upsert('t', ('id', 'a', 'b'), 'id', {'b': 'now()'})
    assert up == 'INSERT INTO t (id, a, b) VALUES (%s, %s, now()) ON CONFLICT (id) DO UPDATE SET a = excluded.a, b = excluded.b'
    assert POSTGRES.migration_lock() and SQLITE.migration_lock() is None


def test_session_header_is_json_text(sql_backend):
    store = sql_backend.store()
    store.save(session('h', metadata={'b': 1, 'a': 2}))
    with store.connector.transaction() as cur:
        cur.execute(store.dialect.sql('SELECT header, status, event_count FROM agent_tracer_sessions WHERE id = ?'), ('h',))
        header, status, count = cur.fetchone()
    assert list(json.loads(header)['metadata']) == ['b', 'a'] and status == 'running' and count == 0
