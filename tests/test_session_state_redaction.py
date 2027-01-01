"""Session.state is stored and served with the same redaction as event payloads.

The example agent puts the user's task text in `s.state`; a credential in that text used to be
written to SQLite in clear even though the matching event payload was masked.
"""
import json
import os

os.environ.setdefault('AGENT_TRACER_DB', ':memory:')

from backend.storage import SQLiteStore
from backend.tracer import Tracer

# Built at runtime so the source holds no literal that a secret scanner would flag.
KEY = 'sk-' + 'ant-api03-' + 'Q7w' * 9
TASK = 'deploy the fix using ' + KEY


def _run_like_example_agent(tracer):
    s = tracer.create()
    s.state = {'task': TASK, 'plan': [], 'files': {}, 'iteration': 0}
    tracer.emit(s, 'agent.start', 'example-agent', {'task': TASK})
    return s


def test_stored_state_is_redacted_like_event_payloads():
    store = SQLiteStore(':memory:')
    tracer = Tracer(store, redaction='secrets')
    _run_like_example_agent(tracer)
    (body,) = store.load()
    assert KEY not in json.dumps(body)
    assert body['state']['task'] == 'deploy the fix using [REDACTED:anthropic_key]'
    assert body['events'][0]['payload']['task'] == body['state']['task']
    assert body['state']['iteration'] == 0 and body['state']['files'] == {}


def test_live_state_stays_usable_by_the_agent():
    tracer = Tracer(SQLiteStore(':memory:'), redaction='secrets')
    s = _run_like_example_agent(tracer)
    assert s.state['task'] == TASK
    assert tracer.redacted_state(s)['task'] == 'deploy the fix using [REDACTED:anthropic_key]'
    assert s.state['task'] == TASK


def test_redaction_off_keeps_state_as_sent():
    store = SQLiteStore(':memory:')
    tracer = Tracer(store, redaction='off')
    _run_like_example_agent(tracer)
    assert store.load()[0]['state']['task'] == TASK


def test_restart_rewrites_state_stored_in_clear_by_older_versions():
    store = SQLiteStore(':memory:')
    body = {'id': 'old', 'status': 'completed', 'events': [], 'breakpoints': [], 'seq': 0,
            'state': {'task': TASK}, 'metadata': {}, 'recorded_at': 1.0}
    with store.db:
        store.db.execute('INSERT INTO sessions VALUES (?, ?)', ('old', json.dumps(body)))
    tracer = Tracer(store, redaction='secrets')
    assert KEY not in json.dumps(store.load())
    assert tracer.redacted_state(tracer.get('old'))['task'].endswith('[REDACTED:anthropic_key]')
