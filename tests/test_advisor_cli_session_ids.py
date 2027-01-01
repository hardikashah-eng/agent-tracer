"""The advisor CLI must keep sessions from different input files apart.

`load_sessions` names a bare event list 'session', so before the fix every such file became a
session called 'session': per-session waste was merged and summed into every row, and a
recommendation that hit three runs said it affected 1 of 3 sessions.
"""
import json

from backend.advisor.__main__ import main as cli_main


def _run_with_duplicate_fetch():
    events, seq = [], 0

    def ev(kind, name, payload, cid):
        nonlocal seq
        seq += 1
        events.append({'seq': seq, 'ts': 1000.0 + seq, 'kind': kind, 'name': name, 'call_id': cid, 'payload': payload})

    ev('llm.before', 'model', {}, 'l0')
    ev('llm.after', 'model', {'usage': {'input_tokens': 1000, 'output_tokens': 10}}, 'l0')
    for i in range(2):
        ev('tool.before', 'get_issue', {'arguments': {'key': 'ABC-1'}}, f't{i}')
        ev('tool.after', 'get_issue', {'result': {'summary': 'same text'}}, f't{i}')
        ev('llm.before', 'model', {}, f'l{i + 1}')
        ev('llm.after', 'model', {'usage': {'input_tokens': 1000, 'output_tokens': 10}}, f'l{i + 1}')
    return events


def _report(tmp_path, files, capsys):
    out = tmp_path / 'report.json'
    assert cli_main([str(f) for f in files] + ['--format', 'json', '--plans', '0', '-o', str(out)]) == 0
    capsys.readouterr()
    return json.loads(out.read_text())


def test_bare_event_list_files_keep_separate_sessions(tmp_path, capsys):
    files = []
    for name in ('run-a', 'run-b', 'run-c'):
        path = tmp_path / f'{name}.json'
        path.write_text(json.dumps(_run_with_duplicate_fetch()))
        files.append(path)
    report = _report(tmp_path, files, capsys)

    assert [s['session_id'] for s in report['sessions']] == ['run-a', 'run-b', 'run-c']
    rec = next(r for r in report['recommendations'] if r['id'] == 'duplicate_fetch:get_issue')
    assert (rec['sessions_affected'], rec['sessions_analyzed']) == (3, 3)
    # Each run wastes the same amount on its own; it must not carry the other runs' waste.
    waste = [m['waste']['duplicate_fetch:get_issue'] for m in report['session_metrics']]
    assert len(set(waste)) == 1
    single = _report(tmp_path, files[:1], capsys)
    assert waste[0] == single['session_metrics'][0]['waste']['duplicate_fetch:get_issue']


def test_sessions_without_ids_in_one_file_are_numbered(tmp_path, capsys):
    path = tmp_path / 'batch.json'
    path.write_text(json.dumps({'sessions': [{'events': _run_with_duplicate_fetch()} for _ in range(2)]}))
    report = _report(tmp_path, [path], capsys)
    assert [s['session_id'] for s in report['sessions']] == ['batch-1', 'batch-2']


def test_colliding_explicit_ids_are_made_unique_and_kept_otherwise(tmp_path, capsys):
    files = []
    for name in ('first', 'second'):
        path = tmp_path / f'{name}.json'
        path.write_text(json.dumps({'id': 'nightly', 'events': _run_with_duplicate_fetch()}))
        files.append(path)
    report = _report(tmp_path, files, capsys)
    assert [s['session_id'] for s in report['sessions']] == ['nightly', 'nightly#2']
    rec = next(r for r in report['recommendations'] if r['id'] == 'duplicate_fetch:get_issue')
    assert rec['sessions_affected'] == 2
