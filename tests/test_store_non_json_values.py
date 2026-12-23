"""In-process emit()/create() with values JSON has no type for must not raise into the agent.

No FastAPI needed: these drive Tracer and SQLiteStore directly."""
import datetime
import decimal
import json
import pathlib

import pytest

from backend.storage import SQLiteStore
from backend.tracer import Tracer


def tracer(redaction='off'):
    return Tracer(SQLiteStore(':memory:'), redaction=redaction)


@pytest.mark.parametrize('value, stored', [
    (datetime.datetime(2026, 12, 24, 9, 30), '2026-12-24 09:30:00'),
    (pathlib.PurePosixPath('src/app.py'), 'src/app.py'),
    (decimal.Decimal('1.50'), '1.50'),
    (b'ok \xff', 'ok \ufffd'),
    ({'b', 'a', 'c'}, ['a', 'b', 'c']),
    (frozenset({2, 1}), [1, 2]),
])
def test_emit_stores_non_json_value_as_text(value, stored):
    t = tracer()
    s = t.create()
    event = t.emit(s, 'tool.after', 'clock', {'result': value, 'success': True})
    assert t.store.load()[0]['events'][0]['payload'] == {'result': stored, 'success': True}
    # The live event (what WebSocket subscribers get) is what was stored, and is valid JSON.
    assert event['payload']['result'] == stored
    assert s.events[-1] is event
    json.dumps(event, allow_nan=False)


def test_tuple_dict_key_becomes_text():
    t = tracer()
    s = t.create()
    t.emit(s, 'tool.after', 'grid', {'cells': {(0, 1): 'x', 'plain': 1}})
    assert t.store.load()[0]['events'][0]['payload'] == {'cells': {'(0, 1)': 'x', 'plain': 1}}


def test_create_with_non_json_metadata():
    t = tracer()
    s = t.create(metadata={'started': datetime.date(2026, 1, 2)})
    assert s.metadata == {'started': '2026-01-02'}
    assert t.store.load()[0]['metadata'] == {'started': '2026-01-02'}


def test_restart_loads_what_the_live_session_showed():
    store = SQLiteStore(':memory:')
    t = Tracer(store, redaction='off')
    s = t.create()
    t.emit(s, 'tool.before', 'read', {'arguments': {'path': pathlib.PurePosixPath('a/b'), 'n': (1, {2})}})
    live = json.loads(json.dumps(s.events))
    assert Tracer(store, redaction='off').get(s.id).events == live


def test_agent_state_is_not_rewritten():
    t = tracer()
    s = t.create()
    when = datetime.datetime(2026, 12, 24)
    s.state['deadline'] = when
    t.emit(s, 'agent.step', 'planner', {'ok': True})
    assert s.state['deadline'] is when
    assert t.store.load()[0]['state'] == {'deadline': '2026-12-24 00:00:00'}


class Config:
    def __init__(self, key):
        self.key = key

    def __str__(self):
        return f"Config(api_key='{self.key}')"


def test_converted_text_is_redacted(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_REDACT', 'secrets')
    key = 'sk-ant-' + 'a1' * 15
    t = tracer(redaction='secrets')
    s = t.create()
    t.emit(s, 'tool.before', 'call', {'cfg': Config(key), 'api_key': Config('plain'), 'tags': {key}})
    body = json.dumps(t.store.load())
    assert key not in body and 'plain' not in body
    assert key not in json.dumps(s.events)


def test_json_session_takes_the_plain_path_unchanged():
    t = tracer()
    s = t.create()
    payload = {'n': 1, 'items': [1, 'two', None], 'nested': {'ok': True}}
    t.emit(s, 'tool.after', 'x', payload)
    assert t.store.load()[0]['events'][0]['payload'] == payload


def test_circular_payload_still_raises_and_rolls_back():
    t = tracer()
    s = t.create()
    loop = {'when': datetime.date(2026, 1, 1)}
    loop['self'] = loop
    with pytest.raises(ValueError):
        t.emit(s, 'tool.after', 'x', {'loop': loop})
    assert s.events == [] and s.seq == 0
