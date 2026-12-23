"""One malformed log must not stop a multi-file import: it is skipped and counted, the rest are stored."""
import json
import logging
import math

import pytest

from backend.importers import MalformedLog, detect, import_paths, parse_file
from backend.importers.__main__ import main as cli_main
from backend.importers.common import read_jsonl
from backend.storage import SQLiteStore
from backend.tracer import Tracer

TS = '2026-12-01T10:00:00Z'


def claude_line(session, **message):
    return {'type': 'user', 'sessionId': session, 'timestamp': TS, 'message': {'role': 'user', **message}}


def write(path, rows):
    path.write_text(''.join((r if isinstance(r, str) else json.dumps(r)) + '\n' for r in rows))
    return path


def good_log(directory):
    return write(directory / 'a-good.jsonl', [claude_line('good', content='Fix the login test')])


BAD_LOGS = {
    'claude tool_use id is a dict': [
        claude_line('bad', content='hi'),
        {'type': 'assistant', 'sessionId': 'bad', 'timestamp': TS,
         'message': {'id': 'm1', 'model': 'claude', 'content': [{'type': 'tool_use', 'id': {'x': 1}, 'name': 'Bash'}]}}],
    'claude tool_result id is a list': [
        {'type': 'user', 'sessionId': 'bad', 'timestamp': TS,
         'message': {'content': [{'type': 'tool_result', 'tool_use_id': ['t'], 'content': 'ok'}]}}],
    'claude message id is a list': [
        {'type': 'assistant', 'sessionId': 'bad', 'timestamp': TS, 'message': {'id': ['m'], 'content': []}}],
    'claude assistant text block holds a number': [
        claude_line('bad', content='hi'),
        {'type': 'assistant', 'sessionId': 'bad', 'timestamp': TS,
         'message': {'id': 'm1', 'model': 'claude', 'content': [{'type': 'text', 'text': 5}]}}],
    'codex call_id is a list': [
        {'type': 'session_meta', 'payload': {'id': 'bad'}},
        {'type': 'response_item', 'timestamp': TS,
         'payload': {'type': 'function_call', 'call_id': ['c'], 'name': 'shell', 'arguments': '{}'}}],
    'codex message content is a number': [
        {'type': 'session_meta', 'payload': {'id': 'bad'}},
        {'type': 'response_item', 'timestamp': TS, 'payload': {'type': 'message', 'role': 'assistant', 'content': 7}}],
}


@pytest.fixture
def tracer(tmp_path):
    return Tracer(SQLiteStore(str(tmp_path / 'trace.sqlite3')))


@pytest.mark.parametrize('name', sorted(BAD_LOGS))
def test_bad_file_is_skipped_and_the_good_one_is_stored(tmp_path, tracer, name):
    logs = tmp_path / 'logs'
    logs.mkdir()
    good_log(logs)
    write(logs / 'b-bad.jsonl', BAD_LOGS[name])
    stats = import_paths([logs], tracer)
    assert (stats['imported'], stats['failed']) == (1, 1)
    assert [s['title'] for s in stats['sessions']] == ['Fix the login test']
    assert len(Tracer(tracer.store).sessions) == 1  # it reached the database, not just memory


def test_bad_file_raises_a_value_error_naming_the_file(tmp_path, caplog):
    bad = write(tmp_path / 'bad.jsonl', BAD_LOGS['claude tool_use id is a dict'])
    with caplog.at_level(logging.WARNING, logger='backend.importers'), pytest.raises(MalformedLog) as info:
        parse_file(detect(bad), bad)
    assert isinstance(info.value, ValueError) and isinstance(info.value.__cause__, TypeError)
    assert str(bad) in str(info.value) and str(bad) in caplog.text


def test_cli_reports_the_bad_file_and_exits_cleanly(tmp_path, tracer, capsys):
    good_log(tmp_path)
    write(tmp_path / 'b-bad.jsonl', BAD_LOGS['codex call_id is a list'])
    assert cli_main([str(tmp_path)], tracer=tracer) == 0
    assert '(0 unchanged, 0 without activity, 1 unreadable)' in capsys.readouterr().out
    assert len(tracer.sessions) == 1


@pytest.mark.parametrize('value', ['NaN', 'Infinity', '-Infinity', '1e999'])
def test_non_finite_number_drops_its_line_not_the_import(tmp_path, tracer, value):
    good_log(tmp_path)
    write(tmp_path / 'b-nan.jsonl', [
        claude_line('nan', content='Run it'),
        '{"type": "assistant", "sessionId": "nan", "timestamp": "%s", "message": {"id": "m1", "model": "claude", '
        '"content": [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"n": %s}}]}}' % (TS, value)])
    stats = import_paths([tmp_path], tracer)
    assert (stats['imported'], stats['failed']) == (2, 0)
    stored = {s.metadata.get('title'): s for s in Tracer(tracer.store).sessions.values()}
    assert set(stored) == {'Fix the login test', 'Run it'}
    assert stored['Run it'].metadata['skipped_lines'] == '1'


def test_finite_floats_are_still_read(tmp_path):
    path = write(tmp_path / 'f.jsonl', ['{"a": 1.5, "b": -2e3, "c": 0.0}'])
    assert list(read_jsonl(path)) == [(1, {'a': 1.5, 'b': -2000.0, 'c': 0.0})]
    assert all(math.isfinite(v) for v in list(read_jsonl(path))[0][1].values())


def test_line_nested_too_deep_is_skipped_during_detection(tmp_path, tracer):
    good_log(tmp_path)
    deep = '[' * 100_000 + ']' * 100_000
    path = write(tmp_path / 'b-deep.jsonl', ['{"type": "user", "sessionId": "deep", "message": {"content": %s}}' % deep,
                                             json.dumps(claude_line('deep', content='After the deep line'))])
    assert detect(path) == 'claude-code'
    stats = import_paths([tmp_path], tracer)
    assert (stats['imported'], stats['failed']) == (2, 0)
    titles = {s.metadata.get('title') for s in tracer.sessions.values()}
    assert titles == {'Fix the login test', 'After the deep line'}
