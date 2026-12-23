"""--header must not be dropped silently: a malformed one is a usage error (exit 2), not an unauthenticated POST."""
import pytest

from backend import otlp_export
from backend.storage import SQLiteStore
from backend.tracer import Session

TOKEN = 'placeholder-token-value'


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    store.save_many([Session(id='run-1', status='completed', events=[], seq=0)])
    store.close()
    return str(path)


@pytest.fixture
def posts(monkeypatch):
    sent = []

    def fake_post(document, endpoint, headers=None, timeout=10.0):
        sent.append(headers)
        return 200

    monkeypatch.setattr(otlp_export, 'post', fake_post)
    return sent


def run(db, *headers):
    argv = ['--db', db, '--session', 'run-1', '--endpoint', 'http://127.0.0.1:4318/v1/traces']
    for h in headers:
        argv += ['--header', h]
    return otlp_export.main(argv)


@pytest.mark.parametrize('bad', [f'Authorization: Bearer {TOKEN}', f'Authorization: Basic {TOKEN}=', 'X-Team',
                                 '=dev', 'X Team=dev'])
def test_malformed_header_is_a_usage_error_and_nothing_is_sent(db, posts, capsys, bad):
    with pytest.raises(SystemExit) as exc:
        run(db, 'X-Team=dev', bad)
    assert exc.value.code == 2
    assert posts == []
    err = capsys.readouterr().err
    assert '--header #2' in err and 'NAME=VALUE' in err
    assert TOKEN not in err


def test_well_formed_headers_are_all_sent(db, posts):
    assert run(db, f'Authorization=Bearer {TOKEN}', 'X-Team=a=b', 'X-Empty=') == 0
    assert posts == [{'Authorization': f'Bearer {TOKEN}', 'X-Team': 'a=b', 'X-Empty': ''}]


def test_parse_headers_directly():
    assert otlp_export.parse_headers([]) == {}
    assert otlp_export.parse_headers(['A=1', 'A=2']) == {'A': '2'}
    with pytest.raises(ValueError):
        otlp_export.parse_headers(['no-equals'])
