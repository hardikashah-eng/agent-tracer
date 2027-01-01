import json
import os

os.environ['AGENT_TRACER_DB'] = ':memory:'

import pytest
from fastapi.testclient import TestClient

from backend import labels
from backend.main import app, label_store
from backend.storage import SQLiteStore
from backend.tracer import Session, tracer


def events():
    return [
        {'seq': 1, 'ts': 10.0, 'kind': 'agent.start', 'name': 'agent', 'call_id': None, 'payload': {}},
        {'seq': 2, 'ts': 11.0, 'kind': 'tool.before', 'name': 'search', 'call_id': 'c1', 'payload': {}},
        {'seq': 3, 'ts': 11.5, 'kind': 'tool.after', 'name': 'search', 'call_id': 'c1', 'payload': {}},
    ]


@pytest.mark.parametrize('value,kind', [(True, 'boolean'), (0.5, 'numeric'), (3, 'numeric'), (' wrong-tool ', 'categorical')])
def test_validate_value_types(value, kind):
    out = labels.validate('quality', value)
    assert out['data_type'] == kind
    assert out['value'] == (value.strip() if isinstance(value, str) else value)


@pytest.mark.parametrize('name,value,comment', [
    ('', True, None), ('has space', True, None), ('-dash', True, None), ('x' * 65, True, None),
    ('ok', None, None), ('ok', [1], None), ('ok', float('nan'), None), ('ok', '', None), ('ok', 'x' * 201, None),
    ('ok', True, 'x' * 2001),
])
def test_validate_rejects(name, value, comment):
    with pytest.raises(ValueError):
        labels.validate(name, value, comment)


def test_targets():
    assert labels.resolve_target(events())['type'] == 'session'
    assert labels.resolve_target(events(), seq=3) == {'type': 'event', 'seq': 3, 'call_id': 'c1',
                                                      'kind': 'tool.after', 'name': 'search'}
    assert labels.resolve_target(events(), call_id='c1') == {'type': 'call', 'seq': 2, 'call_id': 'c1',
                                                             'kind': 'tool', 'name': 'search'}
    with pytest.raises(LookupError):
        labels.resolve_target(events(), seq=99)
    with pytest.raises(LookupError):
        labels.resolve_target(events(), call_id='nope')
    with pytest.raises(ValueError):
        labels.resolve_target(events(), seq=1, call_id='c1')
    with pytest.raises(ValueError):
        labels.resolve_target(events(), seq=True)


def test_store_summary_export_and_orphans(tmp_path):
    store = labels.SQLiteLabels(tmp_path / 'x.sqlite3')
    a = store.add(labels.make_label('s1', events(), {'name': 'correct', 'value': True, 'call_id': 'c1'}, now=1.0))
    store.add(labels.make_label('s1', events(), {'name': 'correct', 'value': False}, now=2.0))
    store.add(labels.make_label('s2', events(), {'name': 'quality', 'value': 4, 'seq': 3}, now=3.0))
    store.add(labels.make_label('s2', events(), {'name': 'quality', 'value': 2}, now=4.0))
    store.add(labels.make_label('s2', events(), {'name': 'root_cause', 'value': 'bad-tool-args', 'comment': 'q was empty'}))
    assert [lab['name'] for lab in store.list('s1')] == ['correct', 'correct']
    assert len(store.list(name='quality')) == 2
    summary = labels.summarize(store.list())
    assert summary['correct'] == {'count': 2, 'sessions': 1, 'targets': {'call': 1, 'session': 1}, 'true': 1, 'false': 1}
    assert summary['quality'] == {'count': 2, 'sessions': 1, 'targets': {'event': 1, 'session': 1},
                                  'mean': 3.0, 'min': 2, 'max': 4}
    assert summary['root_cause']['values'] == {'bad-tool-args': 1}
    rows = labels.export_rows(store.list(), {'s1': {'status': 'failed', 'events': events()}})
    assert rows[0] == {**a, 'session_status': 'failed', 'session_exists': True,
                       'event_kinds': ['tool.before', 'tool.after'], 'duration_ms': 500.0}
    assert rows[2]['session_exists'] is False
    assert not store.delete('s2', a['id'])  # wrong session
    assert store.delete('s1', a['id'])
    assert store.delete_orphans(['s1']) == 3
    assert [lab['session_id'] for lab in store.list()] == ['s1']
    store.close()


def test_labels_api_round_trip():
    s = tracer.create({'purpose': 'labels'})
    start = tracer.emit(s, 'tool.before', 'search', {'arguments': {'q': 'x'}})
    tracer.emit(s, 'tool.after', 'search', {'result': 'none'})
    with TestClient(app) as client:
        url = f'/api/sessions/{s.id}/labels'
        r = client.post(url, json={'name': 'helpful', 'value': False, 'call_id': start['call_id'],
                                   'comment': 'empty result', 'author': 'dev'})
        assert r.status_code == 201
        label = r.json()
        assert label['target'] == {'type': 'call', 'seq': 1, 'call_id': start['call_id'], 'kind': 'tool', 'name': 'search'}
        assert client.post(url, json={'name': 'score', 'value': 0.25}).status_code == 201
        assert client.post(url, json={'name': 'helpful', 'value': True, 'seq': 42}).status_code == 404
        assert client.post(url, json={'name': 'bad name', 'value': True}).status_code == 422
        assert client.post(url, json={'name': 'x', 'value': {'nested': 1}}).status_code == 422
        assert client.post('/api/sessions/missing/labels', json={'name': 'x', 'value': 1}).status_code == 404
        assert [lab['name'] for lab in client.get(url).json()] == ['helpful', 'score']
        assert [lab['name'] for lab in client.get(url, params={'call_id': start['call_id']}).json()] == ['helpful']
        summary = client.get('/api/labels', params={'format': 'summary'}).json()
        assert summary['helpful']['false'] == 1 and summary['score']['mean'] == 0.25
        jsonl = client.get('/api/labels', params={'format': 'jsonl', 'name': 'helpful'})
        assert jsonl.headers['content-type'].startswith('application/x-ndjson')
        [row] = [json.loads(line) for line in jsonl.text.splitlines()]
        assert row['event_kinds'] == ['tool.before', 'tool.after'] and row['comment'] == 'empty result'
        assert client.get('/api/labels', params={'format': 'xml'}).status_code == 422
        assert client.delete(f"{url}/{label['id']}").status_code == 200
        assert client.delete(f"{url}/{label['id']}").status_code == 404
    label_store.delete_orphans([])


def test_cli_export_and_summary(tmp_path, capsys):
    db = tmp_path / 'traces.sqlite3'
    sessions = SQLiteStore(db)
    sessions.save(Session(id='s1', status='completed', events=events(), seq=3))
    sessions.close()
    store = labels.SQLiteLabels(db)
    store.add(labels.make_label('s1', events(), {'name': 'correct', 'value': True, 'call_id': 'c1'}))
    store.close()
    out = tmp_path / 'labels.jsonl'
    assert labels.main(['export', '--db', str(db), '-o', str(out)]) == 0
    [row] = [json.loads(line) for line in out.read_text().splitlines()]
    assert row['session_status'] == 'completed' and row['target']['call_id'] == 'c1'
    assert labels.main(['summary', '--db', str(db)]) == 0
    assert json.loads(capsys.readouterr().out)['correct']['true'] == 1
    with pytest.raises(SystemExit):
        labels.main(['export', '--db', str(tmp_path / 'missing.sqlite3')])


def test_mixed_label_types_remain_distinct_in_api():
    name = 'typed-rubric-example'
    s = tracer.create()
    with TestClient(app) as client:
        url = f'/api/sessions/{s.id}/labels'
        for value in (True, 'True', 1, False):
            assert client.post(url, json={'name': name, 'value': value}).status_code == 201
        result = client.get('/api/labels', params={'format': 'summary', 'name': name}).json()[name]
        assert result['type_conflict'] is True
        assert 'values' not in result and 'mean' not in result
        assert result['values_by_type'] == {
            'boolean': [{'value': False, 'count': 1}, {'value': True, 'count': 1}],
            'categorical': [{'value': 'True', 'count': 1}],
            'numeric': [{'value': 1, 'count': 1}],
        }
