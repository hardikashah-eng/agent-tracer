"""Secrets inside Python tuples are redacted like secrets inside lists.

An in-process agent hands `tracer.emit` / `tracer.checkpoint` plain Python payloads, and
tool arguments are often tuples (`*args`, argv, header pairs). SQLite stores a tuple as a JSON
array, so a tuple the redactor skipped reached the store, the API and the WebSocket verbatim.

No FastAPI imports here, so these run in a bare Python environment.
"""
import json

from backend.redact import redact_events, redact_value
from backend.storage import SQLiteStore
from backend.tracer import Tracer

# Fake values in the shape of real credentials; none is a working secret.
OPENAI_KEY = 'sk-proj-' + 'Z9y8X7w6' * 5
GITHUB_TOKEN = 'ghp_' + 'a1B2c3D4e5' * 4


def _dump(value):
    return json.dumps(value)


def test_secret_in_a_tuple_is_masked():
    out, count = redact_value(('GET', f'token {OPENAI_KEY}'), 'secrets')
    assert count == 1
    assert OPENAI_KEY not in _dump(out)
    assert out == ['GET', 'token [REDACTED:openai_key]']


def test_tuples_nested_in_tool_arguments_are_masked():
    payload = {'arguments': {'argv': ('git', 'push', f'https://x:{GITHUB_TOKEN}@example.invalid/r.git'),
                             'headers': [('Accept', 'json'), ('X-Key', OPENAI_KEY)],
                             'args': ((OPENAI_KEY,),)}}
    out, count = redact_value(payload, 'secrets')
    text = _dump(out)
    assert OPENAI_KEY not in text and GITHUB_TOKEN not in text
    assert count == 3
    assert out['arguments']['headers'][0] == ['Accept', 'json'], 'non-secret items are kept in order'


def test_tuple_without_secrets_keeps_its_items():
    out, count = redact_value({'args': (1, 'two', None, True)}, 'secrets')
    assert count == 0 and out == {'args': [1, 'two', None, True]}


def test_off_mode_leaves_tuples_alone():
    value = {'args': (OPENAI_KEY,)}
    assert redact_value(value, 'off') == (value, 0)


def test_redaction_of_tuples_is_idempotent():
    once, _ = redact_value({'args': (f'k={OPENAI_KEY}',)}, 'secrets')
    twice, count = redact_value(once, 'secrets')
    assert twice == once and count == 0


def test_redact_events_masks_tuples():
    events = [{'kind': 'tool.before', 'name': 'shell', 'payload': {'argv': ('curl', '-H', f'Bearer {OPENAI_KEY}')}}]
    out, count = redact_events(events, 'secrets')
    assert count >= 1 and out[0]['redacted'] == count
    assert OPENAI_KEY not in _dump(out)


def test_tracer_never_stores_a_secret_passed_in_a_tuple():
    store = SQLiteStore(':memory:')
    tracer = Tracer(store=store, redaction='secrets')
    session = tracer.create({'argv': ('agent', f'--key={OPENAI_KEY}')})
    event = tracer.emit(session, 'tool.before', 'http', {'args': ('GET', f'Authorization: token {OPENAI_KEY}')})
    assert event['redacted'] == 1
    assert OPENAI_KEY not in _dump(event['payload'])
    assert OPENAI_KEY not in _dump(session.metadata)
    stored = store.db.execute('SELECT body FROM sessions WHERE id = ?', (session.id,)).fetchone()[0]
    assert OPENAI_KEY not in stored
    assert '[REDACTED:openai_key]' in stored


def test_live_and_restored_events_read_the_same():
    store = SQLiteStore(':memory:')
    tracer = Tracer(store=store, redaction='secrets')
    session = tracer.create()
    tracer.emit(session, 'tool.before', 'run', {'args': ('a', 1)})
    restored = Tracer(store=store, redaction='secrets').sessions[session.id]
    assert session.events[-1]['payload'] == restored.events[-1]['payload'] == {'args': ['a', 1]}
