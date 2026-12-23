"""NaN and Infinity in a payload are stored as null; the event, session and batch are kept."""
import asyncio
import json
import math
import shutil
from pathlib import Path

import pytest

from backend.importers import import_paths
from backend.storage import SQLiteStore
from backend.tracer import Session, Tracer

CLAUDE = Path(__file__).parent / 'fixtures' / 'coding_agents' / 'claude_session.jsonl'


def _no_nonfinite(value):
    return math.isfinite(value) if isinstance(value, float) else (
        all(_no_nonfinite(v) for v in value.values()) if isinstance(value, dict) else
        all(_no_nonfinite(v) for v in value) if isinstance(value, (list, tuple)) else True)


def test_emit_keeps_event_with_nan_and_stores_null(tmp_path):
    db = tmp_path / 'traces.sqlite3'
    t = Tracer(SQLiteStore(db), redaction='off')
    s = t.create()
    t.emit(s, 'tool.before', 'score', {'arguments': {'x': 1}})
    event = t.emit(s, 'tool.after', 'score', {'result': float('nan'), 'success': True,
                                              'metrics': [1.5, float('inf'), (float('-inf'), 2)]})
    assert [e['kind'] for e in s.events] == ['tool.before', 'tool.after'] and s.seq == 2
    assert event['payload'] == {'result': None, 'success': True, 'metrics': [1.5, None, [None, 2]]}
    assert s.events[-1] is event and event['call_id'] == s.events[0]['call_id']
    # What the UI and API see now is strict JSON, and matches what a restart loads.
    json.dumps([s.events, s.state, s.metadata], allow_nan=False)
    t.store.close()
    reloaded = Tracer(SQLiteStore(db), redaction='off').get(s.id)
    assert reloaded.events[-1]['payload'] == event['payload']


def test_live_subscribers_get_the_stored_event():
    t = Tracer(SQLiteStore(':memory:'), redaction='off')
    s = t.create()
    q = asyncio.Queue()
    s.subscribers.add(q)
    t.emit(s, 'llm.after', 'model', {'usage': {'cost': float('nan'), 'output_tokens': 7}})
    assert q.get_nowait()['payload']['usage'] == {'cost': None, 'output_tokens': 7}


def test_nonfinite_dict_key_and_state_are_stored():
    store = SQLiteStore(':memory:')
    s = Session(id='s1', state={float('inf'): 'x', 'ratio': float('nan')}, metadata={'ok': 1})
    store.save(s)
    assert store.load()[0]['state'] == {'Infinity': 'x', 'ratio': None}
    assert store.load()[0]['metadata'] == {'ok': 1}


def test_clean_session_is_not_rebuilt():
    store = SQLiteStore(':memory:')
    events = [{'payload': {'v': 0.25, 'items': (1, 2)}}]
    s = Session(id='s1', events=events)
    store.save(s)
    assert s.events is events and events[0]['payload']['items'] == (1, 2)


def test_circular_payload_still_rejected_without_hanging():
    store = SQLiteStore(':memory:')
    loop = {'v': float('nan')}
    loop['self'] = loop
    with pytest.raises(ValueError):
        store.save(Session(id='s1', events=[{'payload': loop}]))
    assert store.load() == []


def test_otlp_style_batch_with_one_infinity_keeps_every_session():
    t = Tracer(SQLiteStore(':memory:'), redaction='off')
    bad = [{'seq': 1, 'ts': 1.0, 'kind': 'llm.after', 'name': 'm', 'call_id': 'a', 'payload': {'temperature': float('inf')}}]
    good = [{'seq': 1, 'ts': 1.0, 'kind': 'llm.after', 'name': 'm', 'call_id': 'b', 'payload': {'temperature': 0.2}}]
    sessions = t.import_timelines([bad, good])
    assert len(sessions) == 2 and {s.id for s in t.all()} == {s.id for s in sessions}
    assert sessions[0].events[0]['payload']['temperature'] is None
    assert len(t.store.load()) == 2


def test_log_import_with_nan_tool_argument_keeps_all_files(tmp_path):
    logs = tmp_path / 'logs'
    logs.mkdir()
    shutil.copy(CLAUDE, logs / 'clean.jsonl')
    text = CLAUDE.read_text(encoding='utf-8')
    assert '"input":{"command":"pytest tests/test_login.py"}' in text
    (logs / 'nan.jsonl').write_text(
        text.replace('"input":{"command":"pytest tests/test_login.py"}', '"input":{"command":"pytest","timeout":NaN}')
            .replace('sess-claude-1', 'sess-claude-2'), encoding='utf-8')
    t = Tracer(SQLiteStore(':memory:'), redaction='off')
    stats = import_paths([logs], t)
    assert stats['imported'] == 2 and len(t.all()) == 2 and len(t.store.load()) == 2
    for s in t.all():
        assert _no_nonfinite(s.events)
    args = [e['payload']['arguments'] for s in t.all() for e in s.events
            if e['kind'] == 'tool.before' and e['name'] == 'Bash']
    assert {'command': 'pytest', 'timeout': None} in args
