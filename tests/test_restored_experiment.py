"""Context ablation on a restored trace returns its result without appending to the trace."""
import pytest

from backend.experiments import SnapshotNotFound, run_ablation
from backend.storage import SQLiteStore
from backend.tracer import Tracer

MESSAGES = [{'id': 'a', 'role': 'tool', 'content': 'traceback timeout'},
            {'id': 'b', 'role': 'user', 'content': 'fix it'}]


def traced(tracer):
    s = tracer.create()
    snap = tracer.emit(s, 'context.snapshot', 'model', {'messages': MESSAGES})
    tracer.emit(s, 'agent.completed', 'agent')
    s.status = 'completed'
    tracer.persist(s)
    return s, snap['seq']


def test_restored_trace_is_not_changed(tmp_path):
    path = tmp_path / 'traces.db'
    store = SQLiteStore(path)
    s, seq = traced(Tracer(store))
    store.close()
    reopened = SQLiteStore(path)
    restarted = Tracer(reopened)
    restored = restarted.sessions[s.id]
    assert restored.restored
    events, recorded_at = list(restored.events), restored.recorded_at

    result = run_ablation(restarted, restored, seq, ['a'], 30, 7)

    assert result['recorded'] is False
    assert result['removed_ids'] == ['a'] and result['delta'] > 0
    assert restored.events == events and restored.seq == len(events)
    assert restored.recorded_at == recorded_at
    reopened.close()
    # Nothing was persisted either.
    assert Tracer(SQLiteStore(path)).sessions[s.id].events == events


def test_imported_trace_is_not_changed():
    tracer = Tracer()
    events = [{'seq': 1, 'ts': 1.0, 'kind': 'context.snapshot', 'name': 'model', 'payload': {'messages': MESSAGES}}]
    imported, = tracer.import_recorded([{'id': 'claude-1', 'events': events, 'status': 'completed'}])
    assert run_ablation(tracer, imported, 1, ['a'])['recorded'] is False
    assert [e['kind'] for e in imported.events] == ['context.snapshot']


def test_restored_and_live_results_match():
    tracer = Tracer()
    live, seq = traced(tracer)
    first = run_ablation(tracer, live, seq, ['a'], 30, 7)
    live.restored = True
    again = run_ablation(tracer, live, seq, ['a'], 30, 7)
    assert {k: v for k, v in first.items() if k != 'recorded'} == {k: v for k, v in again.items() if k != 'recorded'}


def test_live_trace_still_records_the_experiment():
    tracer = Tracer()
    s, seq = traced(tracer)
    result = run_ablation(tracer, s, seq, ['a'], 30, 7)
    assert result['recorded'] is True
    last = s.events[-1]
    assert (last['kind'], last['name']) == ('experiment.completed', 'context-ablation')
    assert last['payload']['delta'] == result['delta']
    assert 'recorded' not in last['payload']


def test_missing_snapshot_and_unknown_ids():
    tracer = Tracer()
    s, seq = traced(tracer)
    with pytest.raises(SnapshotNotFound):
        run_ablation(tracer, s, seq + 99, ['a'])
    with pytest.raises(ValueError):
        run_ablation(tracer, s, seq, ['missing'])
    assert s.events[-1]['kind'] == 'agent.completed'


def test_route_returns_result_without_changing_restored_trace(monkeypatch):
    pytest.importorskip('fastapi')
    pytest.importorskip('httpx')
    from fastapi.testclient import TestClient
    from backend import main

    tracer = Tracer()
    s, seq = traced(tracer)
    s.restored = True
    before = list(s.events)
    monkeypatch.setattr(main, 'tracer', tracer)
    with TestClient(main.app) as client:
        response = client.post(f'/api/sessions/{s.id}/experiments', json={'snapshot_seq': seq, 'remove_ids': ['a']})
        assert response.status_code == 200
        assert response.json()['recorded'] is False
        assert client.get(f'/api/sessions/{s.id}').json()['events'] == before
        missing = client.post(f'/api/sessions/{s.id}/experiments', json={'snapshot_seq': seq + 99, 'remove_ids': ['a']})
        assert missing.status_code == 404
        unknown = client.post(f'/api/sessions/{s.id}/experiments', json={'snapshot_seq': seq, 'remove_ids': ['zz']})
        assert unknown.status_code == 422
