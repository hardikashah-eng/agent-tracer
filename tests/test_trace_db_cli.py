"""Read-only CLIs must not create a database when --db points at a path that does not exist."""
import json
from types import SimpleNamespace

import pytest

from backend import otlp_export, usage
from backend.advisor.__main__ import main as advisor_main
from backend.perf.__main__ import main as perf_main
from backend.safety.__main__ import main as safety_main
from backend.storage import SQLiteStore


def _missing(tmp_path):
    return tmp_path / 'nope' / 'agent-tracer.sqlite3'


def _assert_nothing_created(tmp_path):
    assert not (tmp_path / 'nope').exists()


def test_usage_missing_db_exits_2_and_creates_nothing(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        usage.main(['--db', str(_missing(tmp_path))])
    assert exc.value.code == 2
    assert 'trace database not found' in capsys.readouterr().err
    _assert_nothing_created(tmp_path)


def test_safety_missing_db_exits_2_and_creates_nothing(tmp_path, capsys):
    assert safety_main(['--db', str(_missing(tmp_path))]) == 2
    assert 'trace database not found' in capsys.readouterr().err
    _assert_nothing_created(tmp_path)


def test_perf_missing_db_exits_2_and_creates_nothing(tmp_path, capsys):
    manifest = tmp_path / 'perf.json'
    manifest.write_text('{}', encoding='utf-8')
    assert perf_main(['--db', str(_missing(tmp_path)), '--manifest', str(manifest)]) == 2
    assert 'trace database not found' in capsys.readouterr().err
    _assert_nothing_created(tmp_path)


def test_advisor_missing_db_exits_2_and_creates_nothing(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        advisor_main(['--db', str(_missing(tmp_path))])
    assert exc.value.code == 2
    assert 'trace database not found' in capsys.readouterr().err
    _assert_nothing_created(tmp_path)


def test_otlp_export_missing_db_exits_2_and_creates_nothing(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        otlp_export.main(['--db', str(_missing(tmp_path)), '--all'])
    assert exc.value.code == 2
    assert 'trace database not found' in capsys.readouterr().err
    _assert_nothing_created(tmp_path)


def test_usage_env_db_that_does_not_exist_is_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv('AGENT_TRACER_DB', str(_missing(tmp_path)))
    with pytest.raises(SystemExit) as exc:
        usage.main([])
    assert exc.value.code == 2
    _assert_nothing_created(tmp_path)


def test_safety_rejects_a_file_that_is_not_sqlite(tmp_path, capsys):
    bogus = tmp_path / 'sessions.json'
    bogus.write_text(json.dumps([{'id': 's', 'events': []}]), encoding='utf-8')
    assert safety_main(['--db', str(bogus)]) == 2
    assert 'not a SQLite trace database' in capsys.readouterr().err
    assert json.loads(bogus.read_text(encoding='utf-8')) == [{'id': 's', 'events': []}]


def test_safety_rejects_a_directory(tmp_path, capsys):
    assert safety_main(['--db', str(tmp_path)]) == 2
    assert 'not a file' in capsys.readouterr().err


def test_existing_database_still_reads(tmp_path, capsys):
    from backend.trace_db import require_trace_db

    db = tmp_path / 'agent-tracer.sqlite3'
    events = [
        {'seq': 1, 'kind': 'llm.before', 'name': 'm', 'call_id': 'a', 'payload': {}},
        {'seq': 2, 'kind': 'llm.after', 'name': 'm', 'call_id': 'a',
         'payload': {'usage': {'input_tokens': 10, 'output_tokens': 2}}},
    ]
    store = SQLiteStore(db)
    store.save(SimpleNamespace(id='s1', status='completed', events=events, breakpoints=[], seq=2, state={},
                               metadata={}, recorded_at=0))
    store.close()
    require_trace_db(db)
    require_trace_db(':memory:')
    assert usage.main(['--db', str(db), '--format', 'json']) == 0
    assert json.loads(capsys.readouterr().out)['totals']['calls'] == 1
