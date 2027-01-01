"""Parallel tool calls from one model response count as one model turn in the harness advisor.

Claude Code writes one log line per content block, so in a response with several tool_use
blocks every block but the last is logged before the response's last line. The advisor used to
count completed model calls in event order, which split one response's parallel calls across
two "model turns" and raised a false chatty_tool recommendation.
"""
import json

from backend.advisor import analyze_sessions
from backend.advisor.model import build_trace
from backend.importers import claude_code, codex


def _line(kind, ts, **fields):
    return {'type': kind, 'sessionId': 'sess-1', 'timestamp': ts, 'uuid': f'u-{ts}', **fields}


def _tool_use(msg_id, ts, tool_id, path):
    return _line('assistant', ts, message={
        'id': msg_id, 'model': 'claude-test', 'role': 'assistant',
        'content': [{'type': 'tool_use', 'id': tool_id, 'name': 'Read', 'input': {'file_path': path}}],
        'usage': {'input_tokens': 100, 'output_tokens': 20}})


def _results(ts, *tool_ids):
    return _line('user', ts, message={'role': 'user', 'content': [
        {'type': 'tool_result', 'tool_use_id': t, 'content': f'body of {t}'} for t in tool_ids]})


def _final(msg_id, ts):
    return _line('assistant', ts, message={'id': msg_id, 'model': 'claude-test', 'role': 'assistant',
                                           'content': [{'type': 'text', 'text': 'Done.'}],
                                           'usage': {'input_tokens': 300, 'output_tokens': 5}})


def _write(tmp_path, name, lines):
    path = tmp_path / name
    path.write_text('\n'.join(json.dumps(line) for line in lines) + '\n')
    return path


def _parallel_session(tmp_path):
    """One response asks for three reads (three log lines), then one final response."""
    return claude_code.parse(_write(tmp_path, 'parallel.jsonl', [
        _line('user', '2026-12-01T10:00:00.000Z', message={'role': 'user', 'content': 'Summarise a, b and c'}),
        _tool_use('msg_1', '2026-12-01T10:00:01.100Z', 'tu_a', '/src/a.py'),
        _tool_use('msg_1', '2026-12-01T10:00:01.200Z', 'tu_b', '/src/b.py'),
        _tool_use('msg_1', '2026-12-01T10:00:01.300Z', 'tu_c', '/src/c.py'),
        _results('2026-12-01T10:00:02.000Z', 'tu_a', 'tu_b', 'tu_c'),
        _final('msg_2', '2026-12-01T10:00:03.000Z'),
    ]))


def _serial_session(tmp_path):
    """Three responses, one read each: a real fan-out across model turns."""
    lines = [_line('user', '2026-12-01T10:00:00.000Z', message={'role': 'user', 'content': 'Summarise a, b and c'})]
    for i, name in enumerate('abc', 1):
        lines.append(_tool_use(f'msg_{i}', f'2026-12-01T10:00:0{2 * i - 1}.000Z', f'tu_{name}', f'/src/{name}.py'))
        lines.append(_results(f'2026-12-01T10:00:0{2 * i}.000Z', f'tu_{name}'))
    lines.append(_final('msg_9', '2026-12-01T10:00:09.000Z'))
    return claude_code.parse(_write(tmp_path, 'serial.jsonl', lines))


def _analyze(session):
    return analyze_sessions([{'id': session['id'], 'events': session['events'], 'status': session['status']}])


def test_parallel_claude_code_tool_calls_share_one_model_turn(tmp_path):
    session = _parallel_session(tmp_path)
    trace = build_trace(session['id'], session['events'])
    assert [c.arguments['file_path'] for c in trace.tool_calls] == ['/src/a.py', '/src/b.py', '/src/c.py']
    assert {c.llm_turn for c in trace.tool_calls} == {1}


def test_parallel_claude_code_tool_calls_are_not_flagged_chatty(tmp_path):
    result = _analyze(_parallel_session(tmp_path))
    detectors = {f['detector'] for f in result['findings']}
    assert 'chatty_tool' not in detectors
    assert 'serial_independent_calls' not in detectors
    assert not any(r['detector'] == 'chatty_tool' for r in result['recommendations'])


def test_serial_reads_across_model_turns_are_still_flagged(tmp_path):
    session = _serial_session(tmp_path)
    trace = build_trace(session['id'], session['events'])
    assert [c.llm_turn for c in trace.tool_calls] == [1, 2, 3]
    assert any(f['detector'] == 'chatty_tool' for f in _analyze(session)['findings'])


def test_codex_tool_calls_count_their_own_response(tmp_path):
    """Codex logs a function_call before the response's token_count; the call still belongs to it."""
    def item(ts, kind, payload):
        return {'timestamp': ts, 'type': kind, 'payload': payload}
    usage = {'input_tokens': 100, 'output_tokens': 20, 'total_tokens': 120}
    lines = [item('2026-12-01T10:00:00.000Z', 'session_meta', {'id': 'codex-1'}),
             item('2026-12-01T10:00:00.100Z', 'event_msg', {'type': 'user_message', 'message': 'list files'})]
    for i in (1, 2):
        lines += [
            item(f'2026-12-01T10:00:0{2 * i - 1}.000Z', 'response_item',
                 {'type': 'function_call', 'name': 'shell', 'call_id': f'c{i}', 'arguments': json.dumps({'cmd': [f'ls {i}']})}),
            item(f'2026-12-01T10:00:0{2 * i - 1}.500Z', 'event_msg',
                 {'type': 'token_count', 'info': {'last_token_usage': usage, 'total_token_usage': {'total_tokens': 120 * i}}}),
            item(f'2026-12-01T10:00:0{2 * i}.000Z', 'response_item',
                 {'type': 'function_call_output', 'call_id': f'c{i}', 'output': 'ok'}),
        ]
    session = codex.parse(_write(tmp_path, 'rollout.jsonl', lines))
    trace = build_trace(session['id'], session['events'])
    assert [c.llm_turn for c in trace.tool_calls] == [1, 2]


def test_tool_without_parent_keeps_event_order_turns():
    """SDK traces without parent_call_id are counted as before."""
    events = [
        {'seq': 1, 'ts': 1.0, 'kind': 'llm.before', 'name': 'm', 'call_id': 'l1', 'payload': {}},
        {'seq': 2, 'ts': 1.1, 'kind': 'tool.before', 'name': 'read_x', 'call_id': 't1', 'payload': {'arguments': {}}},
        {'seq': 3, 'ts': 1.2, 'kind': 'llm.after', 'name': 'm', 'call_id': 'l1', 'payload': {}},
        {'seq': 4, 'ts': 1.3, 'kind': 'tool.after', 'name': 'read_x', 'call_id': 't1', 'payload': {'result': 'r'}},
    ]
    assert [c.llm_turn for c in build_trace('s', events).tool_calls] == [0]
