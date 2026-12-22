"""records() must tolerate events whose stored payload is null or not an object.

No FastAPI import: this exercises backend.replay directly.
"""
import pytest

from backend.replay import evaluate, records


def _call(seq, cid='c1', name='search', args=None, response=None):
    return [dict(seq=seq, kind='tool.before', name=name, call_id=cid, payload={'arguments': args or {'q': 'x'}}),
            dict(seq=seq + 1, kind='tool.after', name=name, call_id=cid, payload=response or {'ok': True})]


@pytest.mark.parametrize('bad', [None, [], 'text'])
def test_unrelated_event_with_non_object_payload_does_not_crash(bad):
    events = [dict(seq=1, kind='agent.start', name='agent', payload=bad)] + _call(2)
    out = records(events)
    assert [c['call_id'] for c in out] == ['c1']
    assert out[0]['arguments'] == {'q': 'x'}
    assert out[0]['response'] == {'ok': True}


def test_event_without_payload_key_still_works():
    events = [dict(seq=1, kind='agent.start', name='agent')] + _call(2)
    assert len(records(events)) == 1


def test_tool_before_with_null_payload_is_a_clean_value_error():
    events = [dict(seq=1, kind='tool.before', name='search', call_id='c1', payload=None)]
    with pytest.raises(ValueError, match='captured arguments'):
        records(events)


def test_call_id_from_payload_still_used_when_top_level_missing():
    events = [dict(seq=1, kind='tool.before', name='search', payload={'call_id': 'p1', 'arguments': {}}),
              dict(seq=2, kind='tool.after', name='search', payload={'call_id': 'p1', 'ok': True})]
    assert records(events)[0]['call_id'] == 'p1'


def test_null_tool_response_is_recorded_as_is_and_replays():
    events = _call(1)
    events[1]['payload'] = None
    calls = records(events)
    assert calls[0]['response'] is None
    report = evaluate(dict(schema_version=1, calls=calls,
                           assertions=[dict(call_id='c1', path=['ok'], equals=True)]))
    assert report['passed'] is False
    assert report['assertions'][0]['actual'] == {'missing_path': ['ok']}
