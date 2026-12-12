"""Secrets never reach the trace store, the API or the WebSocket."""
import json

import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.redact import configured_mode, is_secret_field, redact_events, redact_text, redact_value
from backend.storage import SQLiteStore
from backend.tracer import Tracer

# Fake values in the shape of real credentials; none is a working secret.
SAMPLES = {
    'anthropic_key': 'sk-ant-api03-' + 'A1b2C3d4' * 5,
    'openai_key': 'sk-proj-' + 'Z9y8X7w6' * 5,
    'aws_access_key': 'AKIA' + 'ABCDEFGHIJKLMNOP',
    'github_token': 'ghp_' + 'a1B2c3D4e5' * 4,
    'gitlab_token': 'glpat-' + 'x1Y2z3W4v5U6t7S8r9Q0',
    'slack_token': 'xoxb-' + '123456789012-abcdefABCDEF',
    'google_api_key': 'AIza' + 'Sy' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q',
    'stripe_key': 'sk_' + 'live_' + '4eC39HqLyjWDarjtT1zdp7dc',
    'huggingface_token': 'hf_' + 'aBcDeFgHiJkLmNoPqRsTuVwXyZ012345',
    'jwt': 'eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.dozjgNryP4J3jVmNHl0w5N_XgL0n3I9PlFUP0THsR8U',
}


@pytest.mark.parametrize('kind,secret', SAMPLES.items())
def test_known_credential_shapes_are_masked(kind, secret):
    text, count = redact_text(f'export X={secret} # keep this', 'secrets')
    assert secret not in text and f'[REDACTED:{kind}]' in text and count >= 1
    assert text.endswith('# keep this')


def test_private_key_block():
    pem = '-----BEGIN RSA PRIVATE KEY-----\nMIIEow' + 'A' * 64 + '\n-----END RSA PRIVATE KEY-----'
    text, count = redact_text('key:\n' + pem + '\ndone', 'secrets')
    assert text == 'key:\n[REDACTED:private_key]\ndone' and count == 1


@pytest.mark.parametrize('raw,expected', [
    ('Authorization: Bearer abcdefghijklmnop0123', 'Authorization: Bearer [REDACTED:bearer_token]'),
    ('curl -H "Authorization: Basic dXNlcjpwYXNzd29yZDEyMw=="', 'curl -H "Authorization: Basic [REDACTED:basic_auth]"'),
    ('postgres://app:s3cr3t-pass@db:5432/x', 'postgres://app:[REDACTED:url_password]@db:5432/x'),
    ('API_KEY=abcd1234efgh', 'API_KEY=[REDACTED:assigned_secret]'),
    ('{"password": "Tr0ub4dor&3"}', '{"password": "[REDACTED:assigned_secret]"}'),
    ("db.connect(password='correct-horse-battery')", "db.connect(password='[REDACTED:assigned_secret]')"),
    ('https://api.example.com/v1?api_key=abcd1234efgh&page=2', 'https://api.example.com/v1?api_key=[REDACTED:assigned_secret]&page=2'),
])
def test_contextual_secrets_keep_their_label(raw, expected):
    assert redact_text(raw, 'secrets')[0] == expected


@pytest.mark.parametrize('safe', [
    'password = os.environ["DB_PASSWORD"]',
    '{"password": {"type": "string", "minLength": 12}}',
    'token = get_token()',
    'max_tokens=4096 input_tokens=1200',
    'The secret to success is practice',
    'sk-short',
    'see https://example.com/path@v2',
    'pytest tests/test_login.py -k "auth and not slow"',
])
def test_ordinary_text_and_code_are_left_alone(safe):
    assert redact_text(safe, 'secrets') == (safe, 0)


def test_strict_mode_adds_personal_data():
    raw = 'mail dev@example.com from 10.0.4.17, card 4111 1111 1111 1111, order 1234567890123'
    assert redact_text(raw, 'secrets') == (raw, 0)
    text, count = redact_text(raw, 'strict')
    assert text == 'mail [REDACTED:email] from [REDACTED:ipv4], card [REDACTED:card_number], order 1234567890123'
    assert count == 3


def test_off_mode_is_a_no_op():
    raw = {'api_key': SAMPLES['openai_key']}
    assert redact_value(raw, 'off') == (raw, 0)


def test_secret_field_names():
    for key in ('api_key', 'Authorization', 'X-API-Key', 'client_secret', 'db_password', 'stripe_api_key', 'cookie'):
        assert is_secret_field(key), key
    for key in ('tokens', 'input_tokens', 'max_tokens', 'secretary', 'password_policy', 'key', 'call_id'):
        assert not is_secret_field(key), key


def test_nested_values_are_rebuilt_not_mutated():
    payload = {'headers': {'authorization': 'whatever-value', 'accept': 'json'},
               'messages': [{'content': f'use {SAMPLES["github_token"]} please'}],
               'usage': {'input_tokens': 10, 'access_token': 12345}, 'api_key': ''}
    original = json.loads(json.dumps(payload))
    out, count = redact_value(payload, 'secrets')
    assert payload == original
    assert out['headers'] == {'authorization': '[REDACTED:field]', 'accept': 'json'}
    assert out['messages'][0]['content'] == 'use [REDACTED:github_token] please'
    assert out['usage'] == {'input_tokens': 10, 'access_token': 12345}, 'numbers under secret names are kept'
    assert out['api_key'] == '' and count == 2


def test_redaction_is_idempotent():
    once, _ = redact_value({'text': f'k={SAMPLES["openai_key"]} Bearer abcdefghijklmnop0123', 'password': 'x' * 10}, 'secrets')
    twice, count = redact_value(once, 'secrets')
    assert twice == once and count == 0


def test_configured_mode(monkeypatch):
    assert configured_mode({}) == 'secrets'
    assert configured_mode({'AGENT_TRACER_REDACT': ' Strict '}) == 'strict'
    with pytest.raises(ValueError):
        configured_mode({'AGENT_TRACER_REDACT': 'maybe'})
    monkeypatch.setenv('AGENT_TRACER_REDACT', 'off')
    assert Tracer().redaction == 'off'


def test_tracer_redacts_before_storing_and_marks_events(tmp_path):
    db = tmp_path / 't.sqlite3'
    tracer = Tracer(SQLiteStore(db))
    s = tracer.create({'note': f'key {SAMPLES["anthropic_key"]}'})
    event = tracer.emit(s, 'tool.before', 'bash', {'arguments': {'command': f'curl -H "x-api-key: {SAMPLES["anthropic_key"]}"'}})
    assert event['redacted'] == 1 and SAMPLES['anthropic_key'] not in json.dumps(event)
    plain = tracer.emit(s, 'tool.after', 'bash', {'result': 'ok'})
    assert 'redacted' not in plain
    stored = (tmp_path / 't.sqlite3').read_bytes()
    assert SAMPLES['anthropic_key'].encode() not in stored
    assert SAMPLES['anthropic_key'] not in json.dumps(Tracer(SQLiteStore(db)).get(s.id).metadata)


def test_tracer_off_mode_keeps_payload():
    tracer = Tracer(redaction='off')
    s = tracer.create()
    assert tracer.emit(s, 'x', 'y', {'api_key': 'abc'})['payload']['api_key'] == 'abc'


def test_imported_timelines_are_redacted():
    events = [{'seq': 1, 'ts': 1.0, 'kind': 'tool.before', 'name': 't', 'call_id': 'c', 'parent_call_id': None,
               'payload': {'step_id': SAMPLES['openai_key']}}]
    (session,) = Tracer().import_timelines([events])
    assert session.events[0]['payload']['step_id'] == '[REDACTED:openai_key]' and session.events[0]['redacted'] == 1
    assert events[0]['payload']['step_id'] == SAMPLES['openai_key'], 'caller data is not mutated'
    assert redact_events(events, 'off') == (events, 0)


def test_external_ingest_api_never_echoes_secrets(monkeypatch):
    monkeypatch.setenv('AGENT_TRACER_INGEST_TOKEN', 'test-only')
    client = TestClient(app)
    headers = {'X-Tracer-Token': 'test-only'}
    sid = client.post('/api/external/sessions', json={'metadata': {}}, headers=headers).json()['id']
    res = client.post(f'/api/external/sessions/{sid}/events', headers=headers,
                      json={'kind': 'llm.before', 'name': 'm', 'payload': {'messages': [f'my key is {SAMPLES["openai_key"]}']}})
    assert res.status_code == 200 and SAMPLES['openai_key'] not in res.text
    assert SAMPLES['openai_key'] not in client.get(f'/api/sessions/{sid}').text


def test_deeply_nested_payload_does_not_recurse_forever():
    value = current = {}
    for _ in range(200):
        current['child'] = {}
        current = current['child']
    current['password'] = 'abc'
    out, _ = redact_value(value, 'secrets')
    assert isinstance(out, dict)
