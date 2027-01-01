"""Logs longer than the importer's line cap report every line they leave out, not just one."""
import json

from backend.importers import claude_code, codex, common


def _write(path, rows, blank_every=None):
    lines = []
    for i, row in enumerate(rows):
        lines.append(json.dumps(row))
        if blank_every and i % blank_every == 0:
            lines.append('')
    path.write_text('\n'.join(lines) + '\n')


def test_read_jsonl_counts_every_line_past_the_cap(tmp_path, monkeypatch):
    monkeypatch.setattr(common, 'MAX_LINES', 4)
    path = tmp_path / 'big.jsonl'
    _write(path, [{'n': i} for i in range(10)])
    out = list(common.read_jsonl(path))
    assert [n for n, _ in out[:-1]] == [1, 2, 3, 4]
    assert out[-1] == (None, {'_skipped': 6})


def test_blank_lines_past_the_cap_are_not_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(common, 'MAX_LINES', 2)
    path = tmp_path / 'big.jsonl'
    path.write_text('{"n": 1}\n{"n": 2}\n\n{"n": 3}\n   \n{"n": 4}\n')
    out = list(common.read_jsonl(path))
    assert out[-1] == (None, {'_skipped': 2})


def test_no_cap_no_skipped_marker(tmp_path):
    path = tmp_path / 'small.jsonl'
    _write(path, [{'n': i} for i in range(3)])
    assert all(n is not None for n, _ in common.read_jsonl(path))


def test_truncated_claude_code_session_reports_dropped_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(common, 'MAX_LINES', 3)
    rows = [{'type': 'user', 'sessionId': 's', 'timestamp': f'2026-12-02T08:00:{i:02d}Z',
             'message': {'role': 'user', 'content': f'message {i}'}} for i in range(8)]
    path = tmp_path / 'session.jsonl'
    _write(path, rows)
    session = claude_code.parse(path)
    assert session['metadata']['skipped_lines'] == '5'


def test_truncated_codex_rollout_reports_dropped_lines(tmp_path, monkeypatch):
    monkeypatch.setattr(common, 'MAX_LINES', 3)
    rows = [{'timestamp': '2026-12-02T08:00:00Z', 'type': 'session_meta', 'payload': {'id': 'x'}}]
    rows += [{'timestamp': f'2026-12-02T08:00:{i:02d}Z', 'type': 'event_msg',
              'payload': {'type': 'user_message', 'message': f'hi {i}'}} for i in range(1, 7)]
    path = tmp_path / 'rollout.jsonl'
    _write(path, rows, blank_every=2)
    session = codex.parse(path)
    assert session['metadata']['skipped_lines'] == '5'
