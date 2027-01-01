"""A Codex session's status follows how it ended: only a final aborted turn makes it cancelled.

No FastAPI imports here, so these run in a bare Python environment.
"""
import json

from backend.advisor.metrics import session_success
from backend.advisor.model import build_trace
from backend.importers import codex, import_paths
from backend.overview import overview
from backend.tracer import Tracer


def _row(ts, kind, payload):
    return {'timestamp': f'2026-12-02T08:00:{ts:02d}Z', 'type': kind, 'payload': payload}


def _user(ts, text):
    return _row(ts, 'event_msg', {'type': 'user_message', 'message': text})


def _reply(ts, text):
    return [_row(ts, 'response_item', {'type': 'message', 'role': 'assistant',
                                       'content': [{'type': 'output_text', 'text': text}]}),
            _row(ts, 'event_msg', {'type': 'token_count', 'info': {
                'total_token_usage': {'input_tokens': 100 * ts, 'output_tokens': ts},
                'last_token_usage': {'input_tokens': 100, 'output_tokens': 1}}})]


def _abort(ts):
    return _row(ts, 'event_msg', {'type': 'turn_aborted', 'reason': 'interrupted'})


def _write(tmp_path, rows, name='rollout-2026-12-02T08-00-00-x.jsonl'):
    path = tmp_path / name
    rows = [_row(0, 'session_meta', {'id': name})] + rows
    path.write_text('\n'.join(json.dumps(r) for r in rows))
    return path


def _aborted_then_completed():
    return [_user(1, 'refactor the parser'), _abort(3),
            _user(4, 'only rename the helper instead'), *_reply(6, 'Renamed.')]


def test_abort_then_completed_turn_is_completed(tmp_path):
    s = codex.parse(_write(tmp_path, _aborted_then_completed()))
    assert s['status'] == 'completed'
    kinds = [e['kind'] for e in s['events']]
    assert kinds[-1] == 'agent.completed'
    assert 'turn.aborted' in kinds, 'the aborted turn stays visible on the timeline'


def test_final_aborted_turn_is_cancelled(tmp_path):
    rows = [_user(1, 'fix the test'), *_reply(2, 'Looking.'), _user(3, 'now the docs'), _abort(5)]
    s = codex.parse(_write(tmp_path, rows))
    assert s['status'] == 'cancelled' and s['events'][-1]['kind'] == 'agent.cancelled'


def test_abort_after_completed_turn_followed_only_by_a_prompt_stays_cancelled(tmp_path):
    rows = [_user(1, 'fix the test'), _abort(2), _user(3, 'try again')]
    s = codex.parse(_write(tmp_path, rows))
    assert s['status'] == 'cancelled', 'a prompt with no model reply does not complete the session'


def test_reply_in_progress_when_aborted_does_not_clear_the_abort(tmp_path):
    rows = [_user(1, 'fix the test'),
            _row(2, 'response_item', {'type': 'message', 'role': 'assistant',
                                      'content': [{'type': 'output_text', 'text': 'Start'}]}),
            _abort(3)]
    s = codex.parse(_write(tmp_path, rows))
    assert s['status'] == 'cancelled'
    assert any(e['kind'] == 'llm.after' for e in s['events']), 'the partial reply is still imported'


def test_open_tool_still_wins_over_completed(tmp_path):
    rows = [*_aborted_then_completed(),
            _row(7, 'response_item', {'type': 'function_call', 'name': 'shell', 'arguments': '{}', 'call_id': 'c'})]
    s = codex.parse(_write(tmp_path, rows))
    assert s['status'] == 'interrupted'


def test_consumers_count_recovered_session_as_success(tmp_path):
    _write(tmp_path, _aborted_then_completed())
    tracer = Tracer()
    assert import_paths([tmp_path], tracer)['imported'] == 1
    (s,) = tracer.all()
    assert s.status == 'completed'
    assert session_success(build_trace(s.id, s.events, status=s.status, metadata=s.metadata)) is True
    report = overview([{'id': s.id, 'status': s.status, 'events': s.events, 'metadata': s.metadata}],
                      status='cancelled')
    assert report['matched'] == 0 and report['by_status'] == {'completed': 1}
