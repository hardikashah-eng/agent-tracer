"""A malformed request to the HIL MCP server must come back as an error answer, never stop the stdio server."""
import io
import json

import pytest

from backend.hil import core, mcp_server


@pytest.fixture
def project(tmp_path, monkeypatch):
    (tmp_path / '.hil.json').write_text(json.dumps({'perf_manifest': 'perf/manifest.json'}))
    monkeypatch.delenv('AGENT_HIL_CONFIG', raising=False)
    monkeypatch.setenv('AGENT_HIL_PROJECT', str(tmp_path))
    return tmp_path


def call(name, args):
    reply = mcp_server.handle({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call',
                               'params': {'name': name, 'arguments': args}})
    return reply['result']['isError'], reply['result']['content'][0]['text'].split('\n\n')[0]


@pytest.mark.parametrize('name,args,expected', [
    ('hil_cancel', {}, 'job is required'),
    ('hil_cancel', {'job': ['j1']}, 'job must be a string'),
    ('hil_status', {'job': {'id': 'j1'}}, 'job must be a string'),
    ('hil_wait', {'job': 5}, 'job must be a string'),
    ('hil_wait', {'timeout_minutes': '5'}, 'timeout_minutes must be a non-negative number'),
    ('hil_wait', {'timeout_minutes': float('nan')}, 'timeout_minutes must be a non-negative number'),
    ('hil_wait', {'timeout_minutes': float('inf')}, 'timeout_minutes must be a non-negative number'),
    ('hil_wait', {'timeout_minutes': True}, 'timeout_minutes must be a non-negative number'),
    ('hil_run', {'background': 'false'}, 'background must be true or false'),
    ('hil_suggest', {'applied': 3}, 'applied must be a string'),
    ('hil_status', ['job'], 'arguments must be an object'),
])
def test_wrong_arguments_are_tool_errors(project, name, args, expected):
    assert call(name, args) == (True, expected)


def test_valid_arguments_still_work(project):
    assert call('hil_status', {}) == (False, 'No HIL jobs yet.')
    assert call('hil_cancel', {'job': 'nope'}) == (True, 'Unknown job nope')


def test_unexpected_tool_failure_is_an_error_answer(project, monkeypatch):
    def boom(project, job_id=None):
        raise KeyError('jobs')
    monkeypatch.setattr(core, 'status', boom)
    is_error, text = call('hil_status', {})
    assert is_error
    assert text.startswith('Internal error in hil_status: KeyError')


def test_non_object_params_are_invalid_params():
    for method in ('tools/call', 'initialize'):
        reply = mcp_server.handle({'jsonrpc': '2.0', 'id': 3, 'method': method, 'params': ['x']})
        assert reply == {'jsonrpc': '2.0', 'id': 3, 'error': {'code': -32602, 'message': 'params must be an object'}}


def test_non_object_message_is_invalid_request():
    assert mcp_server.handle([1]) == {'jsonrpc': '2.0', 'id': None, 'error': {'code': -32600, 'message': 'Invalid Request'}}


def test_server_keeps_answering_after_bad_requests(project, monkeypatch):
    lines = [
        '{"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "hil_cancel", "arguments": {}}}',
        '{"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": ["x"]}',
        '[1, 2]',
        '{"jsonrpc": "2.0", "id": 3, "method": "tools/call",'
        ' "params": {"name": "hil_wait", "arguments": {"timeout_minutes": NaN}}}',
        '{"jsonrpc": "2.0", "id": 4, "method": "ping"}',
    ]
    out = io.StringIO()
    monkeypatch.setattr('sys.stdin', io.StringIO('\n'.join(lines) + '\n'))
    monkeypatch.setattr('sys.stdout', out)
    assert mcp_server.main() == 0
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r['id'] for r in replies] == [1, 2, None, 3, 4]
    assert replies[0]['result']['isError']
    assert replies[1]['error']['code'] == -32602
    assert replies[2]['error']['code'] == -32600
    assert replies[3]['result']['isError']
    assert replies[4] == {'jsonrpc': '2.0', 'id': 4, 'result': {}}
