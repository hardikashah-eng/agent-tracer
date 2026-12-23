"""TelemetryClient must not let a non-JSON value break the agent's own tool call.

Before the fix, json.dumps raised TypeError for datetime, Path, bytes, set, Decimal, ...:
a tool returning a datetime had already run when tool() raised, so its result was lost, and
a Path argument stopped the tool from running at all.
"""
import datetime
import decimal
import json
from pathlib import Path

import pytest

from backend import external_client


class _Response:
    def __init__(self, body):
        self.body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self, *args):
        return json.dumps(self.body).encode('utf-8')


@pytest.fixture
def sent(monkeypatch):
    bodies = []

    def fake_urlopen(request, timeout=None):
        bodies.append((request.full_url, request.data))
        return _Response({'id': 'session-1'})

    monkeypatch.setattr(external_client.urllib.request, 'urlopen', fake_urlopen)
    return bodies


def _client():
    client = external_client.TelemetryClient('http://tracer.invalid', 'test-token')
    client.connect()
    return client


def _payloads(sent):
    return [json.loads(data)['payload'] for url, data in sent if url.endswith('/events')]


def test_tool_returning_datetime_keeps_its_result(sent):
    when = datetime.datetime(2026, 12, 24, 9, 30)
    calls = []

    def now():
        calls.append(1)
        return when

    assert _client().tool('clock', {}, now) is when
    assert calls == [1]
    before, after = _payloads(sent)
    assert after == {'result': '2026-12-24 09:30:00', 'success': True}


def test_tool_with_path_argument_runs(sent):
    seen = []
    result = _client().tool('read', {'path': Path('/tmp/notes.txt')}, lambda path: seen.append(path) or 'ok')
    assert result == 'ok'
    assert seen == [Path('/tmp/notes.txt')]
    assert _payloads(sent)[0] == {'arguments': {'path': '/tmp/notes.txt'}}


def test_emit_sends_bytes_sets_and_decimals_as_json(sent):
    _client().emit('tool.after', 'fetch', {
        'body': b'hello \xff', 'tags': {'b', 'a', 'c'}, 'cost': decimal.Decimal('0.25'),
        'nested': [{'when': datetime.date(2026, 1, 2)}],
    })
    assert _payloads(sent) == [{
        'body': 'hello \ufffd', 'tags': ['a', 'b', 'c'], 'cost': '0.25',
        'nested': [{'when': '2026-01-02'}],
    }]


def test_set_order_is_deterministic(sent):
    client = _client()
    client.emit('note', 'n', {'s': {3, 1, 2, 'x'}})
    client.emit('note', 'n', {'s': frozenset(['x', 2, 1, 3])})
    first, second = _payloads(sent)
    assert first == second


def test_plain_json_payload_is_unchanged(sent):
    payload = {'arguments': {'q': 'déjà vu', 'n': 3, 'ok': True, 'none': None, 'xs': [1.5, 'a']}}
    _client().emit('tool.before', 'search', payload)
    body = [data for url, data in sent if url.endswith('/events')][0]
    assert json.loads(body)['payload'] == payload
    assert body == json.dumps({'kind': 'tool.before', 'name': 'search', 'payload': payload,
                               'call_id': None, 'parent_call_id': None}).encode('utf-8')


def test_tool_error_still_reraises_original_exception(sent):
    def broken(path):
        raise ValueError('disk full')

    with pytest.raises(ValueError, match='disk full'):
        _client().tool('write', {'path': Path('/tmp/out')}, broken)
    assert [p.get('error') for p in _payloads(sent)] == [None, 'disk full']
