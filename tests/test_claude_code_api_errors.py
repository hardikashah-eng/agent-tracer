"""Claude Code's own '<synthetic>' assistant records: API failures and local notes are not model replies."""
import json

from backend.importers import claude_code
from backend.overview import summarize_session
from backend.usage import session_usage

SESSION = 'sess-api-errors'


def _user(uuid, ts, text):
    return {'type': 'user', 'sessionId': SESSION, 'uuid': uuid, 'timestamp': ts,
            'message': {'role': 'user', 'content': text}}


def _assistant(uuid, ts, mid, model, text, usage=None, **extra):
    return {'type': 'assistant', 'sessionId': SESSION, 'uuid': uuid, 'timestamp': ts, **extra,
            'message': {'id': mid, 'model': model, 'role': 'assistant', 'type': 'message',
                        'stop_reason': 'end_turn', 'usage': usage or {'input_tokens': 0, 'output_tokens': 0},
                        'content': [{'type': 'text', 'text': text}]}}


OVERLOADED = 'API Error: 529 {"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}'


def _parse(tmp_path, records):
    path = tmp_path / f'{SESSION}.jsonl'
    path.write_text(''.join(json.dumps(r) + '\n' for r in records), encoding='utf-8')
    return claude_code.parse(path)


def _session(tmp_path):
    return _parse(tmp_path, [
        _user('u1', '2026-01-01T00:00:00Z', 'fix the flaky test'),
        _assistant('a1', '2026-01-01T00:00:04Z', 'msg_1', 'claude-sonnet-4-5', 'Looking.',
                   {'input_tokens': 100, 'output_tokens': 20}),
        _user('u2', '2026-01-01T00:00:10Z', 'keep going'),
        _assistant('a2', '2026-01-01T00:00:40Z', 'b0c6a7e2-0000-4000-8000-000000000001', '<synthetic>', OVERLOADED,
                   isApiErrorMessage=True),
        _user('u3', '2026-01-01T00:01:00Z', 'try again'),
        _assistant('a3', '2026-01-01T00:01:05Z', 'b0c6a7e2-0000-4000-8000-000000000002', '<synthetic>',
                   'No response requested.'),
    ])


def test_api_error_record_becomes_a_failed_model_call(tmp_path):
    session = _session(tmp_path)
    errors = [e for e in session['events'] if e['kind'] == 'llm.error']
    assert len(errors) == 1
    err = errors[0]
    assert err['name'] == 'claude-sonnet-4-5'  # the model the failed request was for, not '<synthetic>'
    assert err['payload']['success'] is False
    assert err['payload']['status_code'] == 529 and err['payload']['retryable'] is True
    assert err['payload']['error'].startswith('API Error: 529')
    assert err['error']['type'] == 'api_error' and err['error']['retryable'] is True
    before = [e for e in session['events'] if e['kind'] == 'llm.before' and e['call_id'] == err['call_id']]
    assert len(before) == 1 and before[0]['seq'] < err['seq']
    assert not any(e['kind'] == 'llm.after' and e['call_id'] == err['call_id'] for e in session['events'])


def test_local_note_is_not_a_model_call_and_synthetic_is_never_the_model(tmp_path):
    session = _session(tmp_path)
    assert all(e['name'] != '<synthetic>' for e in session['events'])
    assert not any('No response requested' in json.dumps(e['payload']) for e in session['events'])
    assert session['metadata']['model'] == 'claude-sonnet-4-5'


def test_overview_and_usage_see_the_failure(tmp_path):
    session = _session(tmp_path)
    row = summarize_session(session)
    assert row['llm_calls'] == 2 and row['errors'] == 1 and row['models'] == ['claude-sonnet-4-5']
    assert row['first_error']['kind'] == 'llm.error' and 'API Error: 529' in row['first_error']['message']
    usage = session_usage(session['events'])
    llm = [c for c in usage['calls'] if c['family'] == 'llm']
    assert [c['failed'] for c in llm] == [False, True]
    assert set(usage['by_model']) == {'claude-sonnet-4-5'}


def test_failure_before_any_reply_takes_the_session_model_and_parses_without_status_code(tmp_path):
    session = _parse(tmp_path, [
        _user('u1', '2026-01-01T00:00:00Z', 'hello'),
        _assistant('a1', '2026-01-01T00:00:02Z', 'syn-1', '<synthetic>', 'API Error: Request timed out.',
                   isApiErrorMessage=True),
        _user('u2', '2026-01-01T00:00:10Z', 'again'),
        _assistant('a2', '2026-01-01T00:00:12Z', 'msg_2', 'claude-opus-4-1', 'Hi.', {'input_tokens': 5, 'output_tokens': 1}),
    ])
    err = next(e for e in session['events'] if e['kind'] == 'llm.error')
    assert err['name'] == 'claude-opus-4-1'
    assert 'status_code' not in err['payload'] and err['error']['retryable'] is None
    assert session['metadata']['model'] == 'claude-opus-4-1'


def test_ordinary_replies_are_unchanged(tmp_path):
    session = _parse(tmp_path, [
        _user('u1', '2026-01-01T00:00:00Z', 'hello'),
        _assistant('a1', '2026-01-01T00:00:02Z', 'msg_1', 'claude-sonnet-4-5', 'API Error: is a phrase I can quote.',
                   {'input_tokens': 5, 'output_tokens': 7}),
    ])
    kinds = [e['kind'] for e in session['events']]
    assert 'llm.error' not in kinds and kinds.count('llm.after') == 1
    after = next(e for e in session['events'] if e['kind'] == 'llm.after')
    assert after['name'] == 'claude-sonnet-4-5' and after['payload']['usage']['output_tokens'] == 7


def test_usage_limit_note_counts_as_a_failure(tmp_path):
    session = _parse(tmp_path, [
        _user('u1', '2026-01-01T00:00:00Z', 'hello'),
        _assistant('a1', '2026-01-01T00:00:02Z', 'syn-1', '<synthetic>', 'Claude AI usage limit reached|1767225600'),
    ])
    assert [e['kind'] for e in session['events'] if e['kind'].startswith('llm.')] == ['llm.before', 'llm.error']
