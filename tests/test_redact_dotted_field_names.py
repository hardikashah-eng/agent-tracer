"""Secret field names are found inside dotted attribute names such as `http.request.header.cookie`.

OpenTelemetry's HTTP semantic conventions record headers as `http.request.header.<key>` and
`http.response.header.<key>` (lower-case header name), and gRPC metadata as
`rpc.grpc.request.metadata.<key>`. Before this fix only the bare names (`cookie`,
`authorization`) were masked by name, so a payload or session metadata carrying OTel-style
attributes kept cookies and auth headers in clear text unless their value happened to match a
credential pattern. No FastAPI import, so this runs where the web stack is not installed.
"""
from backend.redact import is_secret_field, redact_events, redact_value
from backend.storage import SQLiteStore
from backend.tracer import Tracer

# Plain made-up values, none in the shape of a real credential and none matching a pattern.
COOKIE = 'sessionid=notreal123abc'
AUTH = 'Token notreal123'
API_KEY = 'notreal-key-value'


def test_otel_header_attribute_names_are_secret():
    for key in ('http.request.header.cookie', 'http.request.header.authorization',
                'http.request.header.proxy-authorization', 'http.request.header.x-api-key',
                'http.response.header.set-cookie', 'rpc.grpc.request.metadata.authorization',
                'HTTP.Request.Header.Cookie', 'headers.Authorization', 'request.headers.cookie'):
        assert is_secret_field(key), key


def test_underscore_spellings_of_header_names_are_secret():
    for key in ('set_cookie', 'proxy_authorization', 'x_api_key', 'x_tracer_token',
                'http.response.header.set_cookie', 'client-secret', 'db-password'):
        assert is_secret_field(key), key


def test_ordinary_dotted_names_are_not_secret():
    for key in ('http.request.header.content-type', 'http.response.header.x-request-id',
                'http.request.method', 'gen_ai.usage.input_tokens', 'llm.token_count.prompt',
                'gen_ai.request.max_tokens', 'http.request.header.cookie-policy', 'config.secretary',
                'auth.password_policy', 'http.request.header.', 'key', 'call_id'):
        assert not is_secret_field(key), key


def test_flattened_otel_attributes_are_masked_by_name():
    payload = {'attributes': {'http.request.method': 'GET',
                              'http.request.header.cookie': COOKIE,
                              'http.request.header.authorization': AUTH,
                              'http.request.header.x-api-key': API_KEY,
                              'http.request.header.content-type': 'application/json',
                              'http.response.status_code': 200}}
    out, count = redact_value(payload, 'secrets')
    assert count == 3
    assert out['attributes'] == {'http.request.method': 'GET',
                                 'http.request.header.cookie': '[REDACTED:field]',
                                 'http.request.header.authorization': '[REDACTED:field]',
                                 'http.request.header.x-api-key': '[REDACTED:field]',
                                 'http.request.header.content-type': 'application/json',
                                 'http.response.status_code': 200}


def test_numbers_under_dotted_secret_names_are_kept_and_off_mode_is_untouched():
    payload = {'http.request.header.cookie': 3, 'http.request.header.authorization': AUTH}
    out, count = redact_value(payload, 'secrets')
    assert out == {'http.request.header.cookie': 3, 'http.request.header.authorization': '[REDACTED:field]'}
    assert count == 1
    assert redact_value(payload, 'off') == (payload, 0)


def test_imported_events_mask_dotted_header_names():
    events = [{'seq': 1, 'ts': 1.0, 'kind': 'tool.after', 'name': 'http', 'call_id': 'c', 'parent_call_id': None,
               'payload': {'http.response.header.set-cookie': COOKIE}}]
    out, total = redact_events(events, 'secrets')
    assert total == 1 and out[0]['redacted'] == 1
    assert out[0]['payload'] == {'http.response.header.set-cookie': '[REDACTED:field]'}


def test_tracer_never_stores_dotted_cookie_or_auth_header(tmp_path):
    db = tmp_path / 't.sqlite3'
    tracer = Tracer(SQLiteStore(db), redaction='secrets')
    session = tracer.create({'http.request.header.cookie': COOKIE})
    event = tracer.emit(session, 'tool.after', 'fetch', {'http.request.header.authorization': AUTH})
    assert event['redacted'] == 1
    stored = db.read_bytes()
    assert COOKIE.encode() not in stored and AUTH.encode() not in stored
