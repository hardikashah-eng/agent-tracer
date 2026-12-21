"""A malformed tools/call must come back as an error answer, never stop the stdio server."""
import io
import json

import pytest

from backend import trace_mcp
from backend.storage import SQLiteStore
from backend.tracer import Session


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    events = [{'seq': 1, 'ts': 1.0, 'kind': 'tool.before', 'name': 'search', 'call_id': None,
               'parent_call_id': None, 'payload': {'arguments': {'q': 'x'}}}]
    store.save_many([Session(id='s1', status='failed', events=events, seq=1, metadata={'branch': 'main'})])
    store.close()
    return str(path)


def call(db, name, args):
    reply = trace_mcp.handle({'jsonrpc': '2.0', 'id': 7, 'method': 'tools/call',
                              'params': {'name': name, 'arguments': args}}, trace_mcp.TraceReader(db))
    return reply['result']['isError'], reply['result']['content'][0]['text']


@pytest.mark.parametrize('name,args,expected', [
    ('get_events', {'session_id': 's1', 'kind': 5}, 'kind must be a string'),
    ('get_events', {'session_id': 's1', 'name': ['search']}, 'name must be a string'),
    ('list_sessions', {'metadata_contains': 5}, 'metadata_contains must be a string'),
    ('list_sessions', {'status': {'is': 'failed'}}, 'status must be a string'),
    ('search_events', {'query': 'x', 'session_id': 5}, 'session_id must be a string'),
    ('search_events', {'query': ['x']}, 'query must be a string'),
    ('find_errors', {'session_id': 5}, 'session_id must be a string'),
])
def test_wrong_argument_types_are_tool_errors(db, name, args, expected):
    is_error, text = call(db, name, args)
    assert is_error
    assert text == expected


def test_valid_arguments_still_work(db):
    is_error, text = call(db, 'get_events', {'session_id': 's1', 'kind': 'tool.*', 'name': 'sea*'})
    assert not is_error and text.startswith('1 of 1 matching events')
    is_error, text = call(db, 'list_sessions', {'status': 'failed', 'metadata_contains': 'MAIN'})
    assert not is_error and text.startswith('1 matching sessions')


def test_unexpected_handler_failure_is_an_error_answer(db, monkeypatch):
    def boom(reader, args):
        raise KeyError('seq')
    monkeypatch.setitem(trace_mcp.HANDLERS, 'find_errors', boom)
    is_error, text = call(db, 'find_errors', {})
    assert is_error
    assert text.startswith('Internal error in find_errors: KeyError')


def test_non_object_params_are_invalid_params(db):
    reader = trace_mcp.TraceReader(db)
    for method in ('tools/call', 'initialize'):
        reply = trace_mcp.handle({'jsonrpc': '2.0', 'id': 3, 'method': method, 'params': ['x']}, reader)
        assert reply == {'jsonrpc': '2.0', 'id': 3, 'error': {'code': -32602, 'message': 'params must be an object'}}


def test_server_keeps_answering_after_a_bad_request(db):
    lines = [
        {'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
         'params': {'name': 'get_events', 'arguments': {'session_id': 's1', 'kind': 5}}},
        {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call', 'params': {'name': {'not': 'hashable'}}},
        {'jsonrpc': '2.0', 'id': 3, 'method': 'initialize', 'params': 'x'},
        {'jsonrpc': '2.0', 'id': 4, 'method': 'ping'},
    ]
    out = io.StringIO()
    stdin = io.StringIO(''.join(json.dumps(m) + '\n' for m in lines) + 'null\n{bad json\n')
    assert trace_mcp.serve(trace_mcp.TraceReader(db), stdin, out) == 0
    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r['id'] for r in replies] == [1, 2, 3, 4, None, None]
    assert replies[0]['result']['isError'] and replies[0]['result']['content'][0]['text'] == 'kind must be a string'
    assert replies[1]['result']['isError']
    assert replies[2]['error']['code'] == -32602
    assert replies[3]['result'] == {}
    assert replies[4]['error']['code'] == -32600
    assert replies[5]['error']['code'] == -32700
