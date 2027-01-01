"""duplicate_fetch must only claim identical results when it compared at least two.

No FastAPI imports: runs without the web stack installed.
"""
from backend.advisor import analyze_sessions


def _session(results):
    """Two or more identical successful `search` calls; None means no result captured."""
    events, seq = [], 0
    for i, result in enumerate(results):
        cid = f't{i}'
        for kind, payload in (('tool.before', {'arguments': {'q': 'x'}}),
                              ('tool.after', {} if result is None else {'result': result})):
            seq += 1
            events.append({'seq': seq, 'ts': 1000.0 + seq, 'kind': kind, 'name': 'search',
                           'call_id': cid, 'payload': payload})
    return {'id': 's1', 'events': events}


def _dup(results):
    found = [f for f in analyze_sessions([_session(results)])['findings'] if f['detector'] == 'duplicate_fetch']
    assert len(found) == 1
    return found[0]


def test_no_captured_results_is_unknown_not_identical():
    f = _dup([None, None])
    assert f['metrics']['identical_results'] is None
    assert f['metrics']['results_compared'] == 0
    assert 'returned the same result' not in f['detail']


def test_one_captured_result_is_unknown_not_identical():
    f = _dup([{'hits': 1}, None])
    assert f['metrics']['identical_results'] is None
    assert f['metrics']['results_compared'] == 1
    assert 'returned the same result' not in f['detail']


def test_two_equal_captured_results_are_identical():
    f = _dup([{'hits': 1}, {'hits': 1}])
    assert f['metrics']['identical_results'] is True
    assert f['metrics']['results_compared'] == 2
    assert f['detail'].endswith('returned the same result.')


def test_different_captured_results_are_not_identical():
    f = _dup([{'hits': 1}, {'hits': 2}, None])
    assert f['metrics']['identical_results'] is False
    assert f['metrics']['results_compared'] == 2
    assert 'returned the same result' not in f['detail']
