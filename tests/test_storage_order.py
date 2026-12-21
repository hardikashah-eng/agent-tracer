"""Sessions keep their creation order across saves and restarts (no FastAPI needed)."""
from backend.storage import SQLiteStore
from backend.tracer import Session, Tracer


def _ids(store):
    return [body['id'] for body in store.load()]


def test_updating_a_session_keeps_its_place_after_reopen(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    a, b = Session(id='a'), Session(id='b')
    store.save(a)
    store.save(b)
    a.status = 'completed'
    a.events.append({'seq': 1, 'kind': 'done', 'name': 'agent', 'ts': 1.0})
    store.save(a)
    store.close()

    reopened = SQLiteStore(path)
    try:
        assert _ids(reopened) == ['a', 'b']
        body = reopened.load()[0]
        assert body['status'] == 'completed' and len(body['events']) == 1
    finally:
        reopened.close()


def test_save_many_updates_in_place(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    a, b, c = Session(id='a'), Session(id='b'), Session(id='c')
    store.save_many([a, b, c])
    a.status, b.status = 'failed', 'completed'
    store.save_many([b, a])
    assert _ids(store) == ['a', 'b', 'c']
    assert [body['status'] for body in store.load()] == ['failed', 'completed', 'created']
    store.close()


def test_tracer_all_keeps_creation_order_after_restart(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    tracer = Tracer(SQLiteStore(path), redaction='off')
    first, second = tracer.create({'name': 'first'}), tracer.create({'name': 'second'})
    tracer.emit(first, 'agent.end', 'agent')  # touches the older session last
    tracer.store.close()

    restarted = Tracer(SQLiteStore(path), redaction='off')
    try:
        assert [s.id for s in restarted.all()] == [first.id, second.id]
        assert restarted.get(first.id).events[-1]['kind'] == 'agent.end'
    finally:
        restarted.store.close()


def test_deleted_session_can_be_saved_again(tmp_path):
    store = SQLiteStore(tmp_path / 'traces.sqlite3')
    a, b = Session(id='a'), Session(id='b')
    store.save_many([a, b])
    store.delete(['a'])
    store.save(a)
    assert _ids(store) == ['b', 'a']
    store.close()
