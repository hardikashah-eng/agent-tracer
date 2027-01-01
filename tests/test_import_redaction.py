"""Coding-agent log imports are redacted before they are stored, like every other ingest path."""
import json

from backend.importers import import_paths
from backend.redact import redact_events
from backend.storage import SQLiteStore
from backend.tracer import Tracer

# Built at run time so no credential-shaped literal sits in the repository.
FAKE_KEY = 'sk-' + 'proj-' + 'Q' * 24
FAKE_BEARER = 'Z' * 20
FAKE_PASSWORD = 'x' * 12


def write_jsonl(path, rows):
    path.write_text('\n'.join(json.dumps(r) for r in rows) + '\n')
    return path


def claude_log(tmp_path):
    rows = [
        {'type': 'user', 'sessionId': 's-red', 'uuid': 'u1', 'timestamp': '2026-12-01T10:00:00Z',
         'message': {'role': 'user', 'content': f'Use the key {FAKE_KEY} to call the API'}},
        {'type': 'assistant', 'sessionId': 's-red', 'uuid': 'a1', 'timestamp': '2026-12-01T10:00:01Z',
         'message': {'id': 'm1', 'role': 'assistant', 'model': 'claude-test', 'stop_reason': 'tool_use',
                     'content': [{'type': 'tool_use', 'id': 't1', 'name': 'Bash',
                                  'input': {'command': f'curl -H "Authorization: Bearer {FAKE_BEARER}" localhost',
                                            'password': FAKE_PASSWORD}}],
                     'usage': {'input_tokens': 3, 'output_tokens': 2}}},
        {'type': 'user', 'sessionId': 's-red', 'uuid': 'u2', 'timestamp': '2026-12-01T10:00:02Z',
         'message': {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 't1', 'is_error': True,
                                                  'content': f'401: key {FAKE_KEY} rejected'}]}},
    ]
    logs = tmp_path / 'logs'
    logs.mkdir(exist_ok=True)
    return write_jsonl(logs / 'claude.jsonl', rows)


def codex_log(tmp_path):
    output = json.dumps({'output': f'auth failed for {FAKE_KEY}', 'metadata': {'exit_code': 1}})
    rows = [
        {'timestamp': '2026-12-02T08:00:00Z', 'type': 'session_meta', 'payload': {'id': 'codex-red', 'cwd': '/w'}},
        {'timestamp': '2026-12-02T08:00:01Z', 'type': 'event_msg',
         'payload': {'type': 'user_message', 'message': 'Deploy the service'}},
        {'timestamp': '2026-12-02T08:00:02Z', 'type': 'response_item',
         'payload': {'type': 'function_call', 'name': 'shell', 'arguments': '{"command":"deploy"}', 'call_id': 'c1'}},
        {'timestamp': '2026-12-02T08:00:03Z', 'type': 'response_item',
         'payload': {'type': 'function_call_output', 'call_id': 'c1', 'output': output}},
    ]
    logs = tmp_path / 'logs'
    logs.mkdir(exist_ok=True)
    return write_jsonl(logs / 'codex.jsonl', rows)


def stored_text(session):
    return json.dumps(session.events) + json.dumps(session.metadata)


def leaked(text):
    return [s for s in (FAKE_KEY, FAKE_BEARER, FAKE_PASSWORD) if s in text]


def test_claude_code_import_masks_prompt_tool_input_title_and_tool_error(tmp_path):
    claude_log(tmp_path)
    tracer = Tracer(redaction='secrets')
    assert import_paths([tmp_path / 'logs'], tracer)['imported'] == 1
    session = tracer.all()[0]
    assert leaked(stored_text(session)) == []
    assert '[REDACTED:openai_key]' in session.metadata['title']
    tool = next(e for e in session.events if e['kind'] == 'tool.before')
    assert tool['payload']['arguments']['password'] == '[REDACTED:field]' and tool['redacted'] == 2
    failure = next(e for e in session.events if e['kind'] == 'tool.error')
    assert '[REDACTED:openai_key]' in failure['error']['message']


def test_codex_failed_tool_output_is_masked_in_error_details(tmp_path):
    codex_log(tmp_path)
    tracer = Tracer(redaction='secrets')
    import_paths([tmp_path / 'logs'], tracer)
    session = tracer.all()[0]
    failure = next(e for e in session.events if e['kind'] == 'tool.error')
    assert FAKE_KEY not in failure['error']['message'] and FAKE_KEY not in json.dumps(failure['payload'])
    assert failure['redacted'] >= 2


def test_secret_never_reaches_sqlite(tmp_path):
    claude_log(tmp_path)
    codex_log(tmp_path)
    db = tmp_path / 'db.sqlite3'
    import_paths([tmp_path / 'logs'], Tracer(SQLiteStore(db), redaction='secrets'))
    restored = Tracer(SQLiteStore(db), redaction='secrets').all()
    assert len(restored) == 2
    assert all(leaked(stored_text(s)) == [] for s in restored)
    assert leaked(db.read_bytes().decode('utf-8', 'ignore')) == []


def test_reimport_still_skips_unchanged_files_under_strict_mode(tmp_path):
    claude_log(tmp_path)
    codex_log(tmp_path)
    tracer = Tracer(redaction='strict')
    assert import_paths([tmp_path / 'logs'], tracer)['imported'] == 2
    again = import_paths([tmp_path / 'logs'], tracer)
    assert again['imported'] == 0 and again['unchanged'] == 2


def test_redaction_off_keeps_imported_text(tmp_path):
    claude_log(tmp_path)
    tracer = Tracer(redaction='off')
    import_paths([tmp_path / 'logs'], tracer)
    assert FAKE_KEY in stored_text(tracer.all()[0])


def test_redact_events_masks_error_details_and_leaves_clean_events_alone():
    clean = {'seq': 1, 'kind': 'tool.after', 'payload': {'result': 'ok'}}
    failed = {'seq': 2, 'kind': 'tool.error', 'payload': {},
              'error': {'type': 'tool_error', 'message': f'bad key {FAKE_KEY}', 'retryable': None}}
    events, total = redact_events([clean, failed], 'secrets')
    assert events[0] is clean and total == 1
    assert events[1]['error'] == {'type': 'tool_error', 'message': 'bad key [REDACTED:openai_key]', 'retryable': None}
    assert events[1]['redacted'] == 1 and FAKE_KEY in failed['error']['message']  # input not mutated
