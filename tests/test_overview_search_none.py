"""Overview text search must not match the word "None" for fields a session does not have.

A session with no goal, or with no errors, used to put the literal text ``None`` into the
searched text, so ``-q none`` or ``-q one`` matched almost every run. No FastAPI imports here,
so this runs without the server extras.
"""
import pytest

from backend import overview as ov


def ev(seq, ts, kind, name, payload=None, call_id=None):
    return {'seq': seq, 'ts': ts, 'kind': kind, 'name': name, 'call_id': call_id, 'payload': payload or {}}


def quiet_run():
    """No goal, no errors, no metadata: nothing in it says "none" or "one"."""
    return {'id': 'quiet-1', 'status': 'completed', 'metadata': {}, 'events': [
        ev(1, 100.0, 'llm.before', 'model-a', call_id='l1'),
        ev(2, 101.0, 'llm.after', 'model-a', call_id='l1'),
        ev(3, 102.0, 'tool.before', 'search', call_id='t1'),
        ev(4, 103.0, 'tool.after', 'search', {'result': 'ok'}, call_id='t1'),
    ]}


def phone_run():
    """The goal really does contain "one" and "none"."""
    return {'id': 'phone-2', 'status': 'completed', 'metadata': {}, 'events': [
        ev(1, 200.0, 'agent.start', 'agent', {'goal': 'Fix the phone parser, none of the tests pass'}),
    ]}


@pytest.mark.parametrize('query', ['none', 'None', 'one', 'non'])
def test_missing_goal_and_error_do_not_match_none(query):
    assert ov.overview([quiet_run()], query=query)['matched'] == 0


def test_real_text_still_matches():
    bodies = [quiet_run(), phone_run()]
    assert [r['id'] for r in ov.overview(bodies, query='none')['sessions']] == ['phone-2']
    assert [r['id'] for r in ov.overview(bodies, query='one')['sessions']] == ['phone-2']
    assert [r['id'] for r in ov.overview(bodies, query='search')['sessions']] == ['quiet-1']
    assert [r['id'] for r in ov.overview(bodies, query='model-a')['sessions']] == ['quiet-1']
    assert [r['id'] for r in ov.overview(bodies, query='QUIET')['sessions']] == ['quiet-1']


def test_error_message_still_matches():
    failed = {'id': 'err-3', 'status': 'failed', 'metadata': {}, 'events': [
        ev(1, 300.0, 'tool.before', 'search', call_id='t1'),
        ev(2, 301.0, 'tool.error', 'search', {'error': 'upstream timeout'}, call_id='t1'),
    ]}
    assert [r['id'] for r in ov.overview([quiet_run(), failed], query='timeout')['sessions']] == ['err-3']
