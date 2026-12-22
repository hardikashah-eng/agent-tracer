"""Claude Code transcripts that log a record twice must not double tool calls or user messages."""
import json

from backend.importers import claude_code

PROMPT = {'type': 'user', 'sessionId': 's1', 'uuid': 'u1', 'timestamp': '2026-12-01T10:00:00Z',
          'message': {'role': 'user', 'content': 'Fix the failing test'}}
CALL = {'type': 'assistant', 'sessionId': 's1', 'uuid': 'a1', 'timestamp': '2026-12-01T10:00:02Z', 'requestId': 'r1',
        'message': {'id': 'msg_1', 'model': 'claude-x', 'usage': {'input_tokens': 10, 'output_tokens': 5},
                    'content': [{'type': 'text', 'text': 'Listing files.'},
                                {'type': 'tool_use', 'id': 'toolu_1', 'name': 'Bash', 'input': {'command': 'ls'}}]}}
RESULT = {'type': 'user', 'sessionId': 's1', 'uuid': 'u2', 'timestamp': '2026-12-01T10:00:03Z',
          'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'toolu_1', 'content': 'a.py'}]}}


def _parse(tmp_path, records):
    path = tmp_path / 's1.jsonl'
    path.write_text(''.join(json.dumps(r) + '\n' for r in records))
    return claude_code.parse(path)


def _kinds(session, kind):
    return [e for e in session['events'] if e['kind'] == kind]


def test_repeated_records_with_same_uuid_import_once(tmp_path):
    session = _parse(tmp_path, [PROMPT, CALL, RESULT, PROMPT, CALL, RESULT])
    assert [e['call_id'] for e in _kinds(session, 'tool.before')] == ['toolu_1']
    assert [e['call_id'] for e in _kinds(session, 'tool.after')] == ['toolu_1']
    assert len(_kinds(session, 'user.message')) == 1
    after = _kinds(session, 'llm.after')
    assert len(after) == 1
    assert after[0]['payload']['tool_calls'] == ['Bash']
    assert after[0]['payload']['text'] == 'Listing files.'
    assert session['status'] == 'completed'


def test_tool_use_relogged_under_new_uuid_is_one_tool_call(tmp_path):
    relogged = dict(CALL, uuid='a1-copy')
    session = _parse(tmp_path, [PROMPT, CALL, relogged, RESULT])
    assert [e['call_id'] for e in _kinds(session, 'tool.before')] == ['toolu_1']
    assert len(_kinds(session, 'tool.after')) == 1


def test_records_without_uuid_are_all_kept(tmp_path):
    first = {k: v for k, v in PROMPT.items() if k != 'uuid'}
    second = dict(first, timestamp='2026-12-01T10:01:00Z', message={'role': 'user', 'content': 'And the lint'})
    session = _parse(tmp_path, [first, second])
    assert len(_kinds(session, 'user.message')) == 2
