"""Calls an importer closed with `.incomplete` never finished; summaries must say so.

The Claude Code, Codex and OTLP importers end a call that was still running when the log
stopped with a `<family>.incomplete` event. The overview and the usage report used to count
that marker as the call's completion, so an interrupted import read as fully finished.
No FastAPI imports here, so this runs without the server extras.
"""
import json

import pytest

from backend import overview, usage
from backend.importers import claude_code, codex


def _claude_log(tmp_path):
    rows = [
        {'type': 'user', 'sessionId': 's1', 'timestamp': '2026-12-01T10:00:00Z',
         'message': {'role': 'user', 'content': 'run the tests'}},
        {'type': 'assistant', 'sessionId': 's1', 'timestamp': '2026-12-01T10:00:05Z',
         'message': {'id': 'm1', 'model': 'claude-x', 'usage': {'input_tokens': 10, 'output_tokens': 5},
                     'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Bash', 'input': {'command': 'pytest'}}]}},
        {'type': 'user', 'sessionId': 's1', 'timestamp': '2026-12-01T10:00:20Z',
         'message': {'role': 'user', 'content': 'still there?'}},
    ]
    path = tmp_path / 'session.jsonl'
    path.write_text('\n'.join(json.dumps(r) for r in rows))
    return claude_code.parse(path)


def _body(session):
    return {'id': session['id'], 'status': session['status'], 'events': session['events'],
            'metadata': session['metadata']}


def test_overview_counts_an_imported_incomplete_tool_as_never_finished(tmp_path):
    session = _claude_log(tmp_path)
    assert session['status'] == 'interrupted'
    assert ('tool.incomplete', 'Bash') in [(e['kind'], e['name']) for e in session['events']]
    row = overview.summarize_session(_body(session))
    assert row['open_calls'] == 1
    assert row['headline'] == 'Interrupted after 20.0s: 1 model and 1 tool calls; 1 call never finished.'


def test_overview_counts_a_codex_incomplete_tool_as_never_finished(tmp_path):
    path = tmp_path / 'rollout.jsonl'
    path.write_text(json.dumps({'timestamp': '2026-12-02T08:00:01Z', 'type': 'response_item',
                                'payload': {'type': 'function_call', 'name': 'shell', 'arguments': '{}',
                                            'call_id': 'c'}}))
    row = overview.summarize_session(_body(codex.parse(path)))
    assert row['open_calls'] == 1 and row['headline'].endswith('1 call never finished.')


def test_finished_calls_are_still_closed():
    events = [
        {'seq': 1, 'ts': 1.0, 'kind': 'tool.before', 'name': 'a', 'call_id': 'x', 'payload': {}},
        {'seq': 2, 'ts': 2.0, 'kind': 'tool.after', 'name': 'a', 'call_id': 'x', 'payload': {}},
        {'seq': 3, 'ts': 3.0, 'kind': 'tool.before', 'name': 'b', 'call_id': 'y', 'payload': {}},
        {'seq': 4, 'ts': 4.0, 'kind': 'tool.error', 'name': 'b', 'call_id': 'y', 'payload': {'error': 'boom'}},
    ]
    row = overview.summarize_session({'id': 'ok', 'status': 'completed', 'events': events})
    assert row['open_calls'] == 0
    report = usage.session_usage(events)
    assert [c['open'] for c in report['calls']] == [False, False]
    assert report['by_tool']['a']['duration_ms'] == 1000.0


def test_usage_marks_an_incomplete_call_open_without_a_made_up_duration(tmp_path):
    report = usage.session_usage(_claude_log(tmp_path)['events'])
    bash = next(c for c in report['calls'] if c['name'] == 'Bash')
    assert bash['open'] is True and bash['duration_ms'] is None and bash['end_seq'] is not None
    assert report['by_tool']['Bash'] == {**report['by_tool']['Bash'], 'calls': 1, 'errors': 0, 'duration_ms': 0.0}
    llm = next(c for c in report['calls'] if c['family'] == 'llm')
    assert llm['open'] is False and llm['duration_ms'] == pytest.approx(5000.0)


def test_incomplete_marker_still_pairs_with_its_start():
    # The marker consumes the start, so it does not show up as a second, start-less call.
    events = [
        {'seq': 1, 'ts': 1.0, 'kind': 'llm.before', 'name': 'm', 'call_id': None, 'payload': {}},
        {'seq': 2, 'ts': 9.0, 'kind': 'llm.incomplete', 'name': 'm', 'call_id': None, 'payload': {}},
    ]
    calls = usage.session_usage(events)['calls']
    assert len(calls) == 1 and calls[0]['open'] is True and calls[0]['start_seq'] == 1
