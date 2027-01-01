"""`overview` and `labels` CLIs: a --db that exists but is not a SQLite file is a usage error, not a traceback.

No FastAPI import here, so these run where the API's dependencies are not installed.
"""
import json

import pytest

from backend import labels, overview
from backend.storage import SQLiteStore
from backend.tracer import Session

CLIS = [
    pytest.param(lambda db: overview.main(['--db', db]), id='overview'),
    pytest.param(lambda db: labels.main(['summary', '--db', db]), id='labels-summary'),
    pytest.param(lambda db: labels.main(['export', '--db', db]), id='labels-export'),
]


def _bad_paths(tmp_path):
    folder = tmp_path / 'traces'
    folder.mkdir()
    export = tmp_path / 'sessions.json'
    export.write_text(json.dumps([{'id': 's1', 'events': []}]), encoding='utf-8')
    empty = tmp_path / 'empty.sqlite3'
    empty.write_bytes(b'')
    return {'folder': folder, 'json': export, 'empty': empty}


@pytest.mark.parametrize('run', CLIS)
@pytest.mark.parametrize('kind', ['folder', 'json', 'empty'])
def test_non_sqlite_db_is_a_usage_error(tmp_path, capsys, run, kind):
    path = _bad_paths(tmp_path)[kind]
    before = path.read_bytes() if path.is_file() else None
    with pytest.raises(SystemExit) as exit_info:
        run(str(path))
    assert exit_info.value.code == 2
    assert 'not a SQLite trace database file' in capsys.readouterr().err
    if before is not None:
        assert path.read_bytes() == before  # a read-only command wrote nothing into it


@pytest.mark.parametrize('run', CLIS)
def test_real_trace_db_still_works(tmp_path, capsys, run):
    db = tmp_path / 'agent-tracer.sqlite3'
    store = SQLiteStore(db)
    store.save(Session(id='s1', metadata={'goal': 'check the db guard'}))
    store.close()
    assert run(str(db)) == 0
    capsys.readouterr()
