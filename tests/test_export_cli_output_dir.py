"""labels / otlp_export CLIs: -o into a missing directory, and -o write errors (no FastAPI needed)."""
import json
from types import SimpleNamespace

from backend import labels, otlp_export
from backend.storage import SQLiteStore

EVENTS = [
    {'seq': 1, 'ts': 1_700_000_001, 'kind': 'agent.start', 'name': 'coder', 'call_id': None, 'payload': {}},
    {'seq': 2, 'ts': 1_700_000_002, 'kind': 'llm.before', 'name': 'model-a', 'call_id': 'c1', 'payload': {}},
    {'seq': 3, 'ts': 1_700_000_003, 'kind': 'llm.after', 'name': 'model-a', 'call_id': 'c1',
     'payload': {'usage': {'input_tokens': 10, 'output_tokens': 2}}},
]


def make_db(tmp_path):
    db = str(tmp_path / 'trace.sqlite3')
    store = SQLiteStore(db)
    store.save(SimpleNamespace(id='run-1', status='done', events=EVENTS, breakpoints=[], seq=3, state={},
                               metadata={}, recorded_at=1_700_000_000))
    store.close()
    label_store = labels.SQLiteLabels(db)
    label_store.add(labels.make_label('run-1', EVENTS, {'name': 'correct', 'value': True, 'call_id': 'c1'}))
    label_store.close()
    return db


def test_labels_export_into_missing_directory(tmp_path, capsys):
    db = make_db(tmp_path)
    out = tmp_path / 'datasets' / 'v1' / 'labels.jsonl'
    assert labels.main(['export', '--db', db, '-o', str(out)]) == 0
    rows = [json.loads(line) for line in out.read_text().splitlines()]
    assert [r['name'] for r in rows] == ['correct']
    assert 'Wrote 1 labels to' in capsys.readouterr().err


def test_labels_summary_unwritable_output_is_a_clear_error(tmp_path, capsys):
    db = make_db(tmp_path)
    target = tmp_path / 'is_a_dir'
    target.mkdir()
    assert labels.main(['summary', '--db', db, '-o', str(target)]) == 2
    err = capsys.readouterr().err
    assert 'error: cannot write labels to' in err and 'Traceback' not in err


def test_otlp_export_into_missing_directory(tmp_path, capsys):
    db = make_db(tmp_path)
    out = tmp_path / 'otlp' / 'ci' / 'traces.json'
    assert otlp_export.main(['--db', db, '--all', '-o', str(out)]) == 0
    doc = json.loads(out.read_text())
    assert doc['resourceSpans'], 'expected the session to be exported'
    assert 'Wrote 1 sessions' in capsys.readouterr().err


def test_otlp_export_unwritable_output_is_a_clear_error(tmp_path, capsys):
    db = make_db(tmp_path)
    target = tmp_path / 'is_a_dir'
    target.mkdir()
    assert otlp_export.main(['--db', db, '--all', '-o', str(target)]) == 2
    captured = capsys.readouterr()
    assert 'error: cannot write OTLP/JSON to' in captured.err
    assert captured.out == ''  # no half-reported success, nothing dumped to stdout instead
