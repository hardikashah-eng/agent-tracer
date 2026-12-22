"""Metadata search must match what the user typed, not the JSON-escaped form of it.

Covers the overview query (``GET /api/overview?q=``, ``python -m backend.overview -q``) and the
trace MCP ``list_sessions`` ``metadata_contains`` filter. No FastAPI import, so this runs without it.
"""
import json

import pytest

from backend import trace_mcp
from backend import overview as ov
from backend.overview import overview
from backend.storage import SQLiteStore
from backend.tracer import Session

METADATA = {'project': '感知-planner', 'owner': 'José', 'repo': 'C:\\work\\agent', 'note': 'say "hi"',
            'tags': ['nightly', 'Größe'], 'nested': {'run': {'label': 'été'}}, 'flag': True}


def body(sid='s-meta', metadata=None):
    return {'id': sid, 'status': 'completed', 'metadata': METADATA if metadata is None else metadata,
            'events': [{'seq': 1, 'ts': 1000.0, 'kind': 'agent.start', 'name': 'agent', 'payload': {}}]}


TYPED = ['感知', '感知-planner', 'josé', 'JOSÉ', 'C:\\work\\agent', 'C:\\work', 'say "hi"', 'größe', 'été']


@pytest.mark.parametrize('query', TYPED)
def test_overview_query_matches_metadata_as_typed(query):
    assert overview([body()], query=query)['matched'] == 1


@pytest.mark.parametrize('query', ['u611f', '\\u00e9', 'u00e9'])
def test_overview_query_does_not_match_json_escape_sequences(query):
    assert overview([body()], query=query)['matched'] == 0


def test_overview_query_still_matches_keys_json_and_plain_ascii():
    for query in ('project', '"project": "', 'nightly', 'true', 'True'):
        assert overview([body()], query=query)['matched'] == 1, query
    assert overview([body()], query='no-such-text')['matched'] == 0


def test_metadata_text_handles_non_dict_and_empty_metadata():
    assert ov.metadata_text({}) == '{}'
    assert 'café' in ov.metadata_text(['café'])
    assert 'None' not in ov.metadata_text({'a': None}).split('\n')[1:]


@pytest.fixture
def db(tmp_path):
    path = tmp_path / 'traces.sqlite3'
    store = SQLiteStore(path)
    store.save_many([
        Session(id='aaa-meta', status='completed', events=body()['events'], seq=1, metadata=METADATA),
        Session(id='bbb-plain', status='completed', events=body()['events'], seq=1, metadata={'branch': 'main'}),
    ])
    store.close()
    return str(path)


def list_ids(db, **args):
    reply = trace_mcp.handle({'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                              'params': {'name': 'list_sessions', 'arguments': args}}, trace_mcp.TraceReader(db))
    result = reply['result']
    assert not result['isError'], result
    return [s['id'] for s in json.loads(result['content'][0]['text'].partition('\n\n')[2])['sessions']]


@pytest.mark.parametrize('needle', TYPED)
def test_trace_mcp_metadata_contains_matches_as_typed(db, needle):
    assert list_ids(db, metadata_contains=needle) == ['aaa-meta']


def test_trace_mcp_metadata_contains_ignores_escape_sequences(db):
    assert list_ids(db, metadata_contains='u611f') == []
    assert list_ids(db, metadata_contains='main') == ['bbb-plain']
