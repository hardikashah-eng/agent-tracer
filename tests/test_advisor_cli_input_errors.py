"""The advisor CLI reports bad input files and arguments as one-line errors (exit 2), not tracebacks."""
import json
from pathlib import Path

import pytest

from backend.advisor.__main__ import main

SESSION = {'id': 's1', 'events': [{'kind': 'user_message', 'payload': {'text': 'hi'}, 'ts': 1}]}


@pytest.fixture
def ok(tmp_path):
    path = tmp_path / 'ok.json'
    path.write_text(json.dumps(SESSION))
    return str(path)


def _write(tmp_path, name, text):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _error(capsys, argv):
    with pytest.raises(SystemExit) as exc:
        main(argv)
    assert exc.value.code == 2
    err = capsys.readouterr().err
    assert 'Traceback' not in err
    lines = [line for line in err.splitlines() if 'error:' in line]
    assert len(lines) == 1, err
    return lines[0]


@pytest.mark.parametrize('scope', ['team', '=value'])
def test_scope_without_key_value_is_an_argument_error(tmp_path, ok, capsys, scope):
    line = _error(capsys, [ok, '--ledger', str(tmp_path / 'ledger.json'), '--apply', 'x', '--scope', scope])
    assert 'argument --scope' in line and 'KEY=VALUE' in line
    assert not (tmp_path / 'ledger.json').exists()


def test_scope_value_may_contain_equals_or_be_empty(tmp_path, ok):
    # Unchanged behaviour: split on the first '='; an empty value is allowed.
    # The recommendation id does not exist, so main returns 1 before writing; parsing must not fail.
    assert main([ok, '--ledger', str(tmp_path / 'l.json'), '--apply', 'nope', '--scope', 'a=b=c', '--scope', 'x=']) == 1


def test_missing_session_file(tmp_path, capsys):
    line = _error(capsys, [str(tmp_path / 'missing.json')])
    assert 'session file' in line and 'missing.json' in line and 'no such file' in line


def test_session_file_is_a_directory(tmp_path, capsys):
    line = _error(capsys, [str(tmp_path)])
    assert 'is a directory' in line


def test_session_file_bad_json(tmp_path, capsys):
    line = _error(capsys, [_write(tmp_path, 'bad.json', '{bad')])
    assert 'invalid JSON at line 1 column 2' in line


def test_session_file_not_utf8(tmp_path, capsys):
    path = tmp_path / 'bin.json'
    path.write_bytes(b'\xff\xfe\x00')
    line = _error(capsys, [str(path)])
    assert 'not UTF-8' in line


def test_session_file_unreadable(tmp_path, ok, capsys, monkeypatch):
    real = Path.read_text

    def deny(self, *a, **k):
        if str(self) == ok:
            raise PermissionError(13, 'Permission denied', ok)
        return real(self, *a, **k)

    monkeypatch.setattr(Path, 'read_text', deny)
    line = _error(capsys, [ok])
    assert 'cannot read (Permission denied)' in line


def test_session_file_wrong_shape(tmp_path, capsys):
    line = _error(capsys, [_write(tmp_path, 'n.json', '42')])
    assert 'Unrecognised session format' in line


def test_otel_file_wrong_shape(tmp_path, capsys):
    line = _error(capsys, [_write(tmp_path, 'n.json', '[1, 2]'), '--otel'])
    assert 'OTLP/JSON export object' in line


@pytest.mark.parametrize('option', ['--catalog', '--config', '--evaluate-plan'])
def test_missing_option_file(tmp_path, ok, capsys, option):
    line = _error(capsys, [ok, option, str(tmp_path / 'missing.json')])
    assert option in line and 'no such file' in line


@pytest.mark.parametrize('option', ['--catalog', '--config', '--evaluate-plan', '--ledger'])
def test_bad_json_option_file(tmp_path, ok, capsys, option):
    line = _error(capsys, [ok, option, _write(tmp_path, 'bad.json', '{bad')])
    assert option in line and 'invalid JSON' in line


@pytest.mark.parametrize('option,text,expected', [
    ('--catalog', '[1]', 'expected a JSON object, got list'),
    ('--config', '[1]', 'expected a JSON object, got list'),
    ('--evaluate-plan', '"x"', 'expected a JSON object, got str'),
    ('--ledger', '{"a": 1}', 'expected a JSON array, got dict'),
])
def test_wrong_top_level_type(tmp_path, ok, capsys, option, text, expected):
    line = _error(capsys, [ok, option, _write(tmp_path, 'f.json', text)])
    assert expected in line


def test_config_unknown_setting(tmp_path, ok, capsys):
    line = _error(capsys, [ok, '--config', _write(tmp_path, 'c.json', '{"nope": 1}')])
    assert 'unknown setting(s) nope' in line and 'duplicate_min' in line


@pytest.mark.parametrize('value', ['"3"', 'true', '2.5', 'null'])
def test_config_integer_setting_needs_an_integer(tmp_path, ok, capsys, value):
    line = _error(capsys, [ok, '--config', _write(tmp_path, 'c.json', '{"duplicate_min": %s}' % value)])
    assert 'duplicate_min must be an integer' in line


def test_config_float_setting_accepts_int(tmp_path, ok, capsys):
    cfg = _write(tmp_path, 'c.json', '{"low_use_ratio": 1, "duplicate_min": 3, "overhead_min_ms": 99.5}')
    assert main([ok, '--config', cfg, '--format', 'json', '-o', str(tmp_path / 'r.json')]) == 0


def test_plan_missing_fields(tmp_path, ok, capsys):
    line = _error(capsys, [ok, '--evaluate-plan', _write(tmp_path, 'p.json', '{"experiment_id": "e"}')])
    assert 'not a verification plan' in line and 'design.pairs_required' in line
    assert 'experiment_id,' not in line


def test_plan_checked_before_the_analysis_runs(tmp_path, ok, capsys, monkeypatch):
    import backend.advisor.__main__ as cli
    monkeypatch.setattr(cli, 'analyze_sessions', lambda *a, **k: pytest.fail('analysis ran before input checks'))
    _error(capsys, [ok, '--evaluate-plan', str(tmp_path / 'missing.json')])


def test_unwritable_output(tmp_path, ok, capsys):
    line = _error(capsys, [ok, '-o', str(tmp_path / 'no-such-dir' / 'r.md')])
    assert '-o' in line and 'cannot write' in line


def test_missing_ledger_is_still_a_new_ledger(tmp_path, ok):
    # A --ledger path that does not exist yet is valid: --apply creates it.
    assert main([ok, '--ledger', str(tmp_path / 'new.json'), '--format', 'json', '-o', str(tmp_path / 'r.json')]) == 0
