"""A secret-named field is masked whether it holds a string, a list or an object.

Before this fix only a *string* under `cookie`, `password`, `authorization` and the like was
masked; a list (Node's `set-cookie` header is always an array) or an object passed through as is.
No FastAPI import, so this runs where the web stack is not installed.
"""
import json

from backend.redact import redact_events, redact_value
from backend.storage import SQLiteStore
from backend.tracer import Tracer

# Plain made-up values, none in the shape of a real credential.
COOKIE_A = 'sessionid=notreal123abc'
COOKIE_B = 'csrftoken=fake9'


def test_list_under_secret_field_is_masked():
    out, count = redact_value({'set-cookie': [COOKIE_A, COOKIE_B]}, 'secrets')
    assert out == {'set-cookie': ['[REDACTED:field]', '[REDACTED:field]']}
    assert count == 2


def test_object_under_secret_field_is_masked():
    payload = {'password': {'current': 'plainfake1', 'previous': 'plainfake0'}}
    out, count = redact_value(payload, 'secrets')
    assert out == {'password': {'current': '[REDACTED:field]', 'previous': '[REDACTED:field]'}}
    assert count == 2


def test_nested_containers_under_secret_field_are_masked():
    payload = {'headers': {'Cookie': [['a=notreal1'], {'raw': 'b=notreal2'}]}}
    out, count = redact_value(payload, 'secrets')
    assert out == {'headers': {'Cookie': [['[REDACTED:field]'], {'raw': '[REDACTED:field]'}]}}
    assert count == 2


def test_short_values_in_a_list_are_masked_too():
    # `Token abc` is too short for any pattern; only the field name says it is a credential.
    out, count = redact_value({'authorization': ['Token abc']}, 'secrets')
    assert out == {'authorization': ['[REDACTED:field]']} and count == 1


def test_numbers_booleans_and_empty_strings_keep_documented_behaviour():
    payload = {'access_token': [12345, True, None, ''], 'password': {'length': 12, 'set': False}}
    out, count = redact_value(payload, 'secrets')
    assert out == payload and count == 0


def test_containers_are_rebuilt_not_mutated_and_idempotent():
    payload = {'cookie': [COOKIE_A], 'client_secret': {'v': 'plainfake2'}}
    original = json.loads(json.dumps(payload))
    once, count = redact_value(payload, 'secrets')
    assert payload == original and count == 2
    twice, again = redact_value(once, 'secrets')
    assert twice == once and again == 0


def test_off_mode_keeps_containers():
    payload = {'set-cookie': [COOKIE_A]}
    assert redact_value(payload, 'off') == (payload, 0)


def test_imported_events_mask_list_valued_secret_fields():
    events = [{'seq': 1, 'ts': 1.0, 'kind': 'tool.after', 'name': 'http', 'call_id': 'c', 'parent_call_id': None,
               'payload': {'response': {'headers': {'set-cookie': [COOKIE_A, COOKIE_B]}}}}]
    out, total = redact_events(events, 'secrets')
    assert total == 2 and out[0]['redacted'] == 2
    assert COOKIE_A not in json.dumps(out) and COOKIE_B not in json.dumps(out)


def test_tracer_never_stores_list_valued_cookie(tmp_path):
    db = tmp_path / 't.sqlite3'
    tracer = Tracer(SQLiteStore(db), redaction='secrets')
    session = tracer.create({'cookie': [COOKIE_A]})
    event = tracer.emit(session, 'tool.after', 'fetch', {'headers': {'set-cookie': [COOKIE_B]}})
    assert event['redacted'] == 1
    stored = db.read_bytes()
    assert COOKIE_A.encode() not in stored and COOKIE_B.encode() not in stored
