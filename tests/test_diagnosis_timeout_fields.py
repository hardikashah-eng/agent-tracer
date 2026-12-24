"""A timeout hypothesis comes from what a failed event says about its failure, not from quoted content.

No FastAPI needed: these call backend.diagnosis.diagnose directly.
"""
from backend.diagnosis import diagnose


def ids(events):
    return [h['id'] for h in diagnose(events)['hypotheses']]


def failed(payload, kind='tool.error', seq=1, **extra):
    return dict(seq=seq, kind=kind, name='Bash', payload=payload, **extra)


def test_timeout_in_tool_output_past_the_error_preview_is_not_a_timeout():
    # Claude Code and Codex imports: payload.error is the first 500 chars of the output,
    # payload.result the first 2000; the word only appears in the longer quoted result.
    output = 'E' * 600 + ' see docs/timeouts.md for retry settings'
    events = [failed({'result': output, 'success': False, 'source': 'claude_code', 'error': output[:500]})]
    assert ids(events) == ['execution_error']


def test_timeout_in_arguments_or_state_is_not_a_timeout():
    assert ids([failed({'error': 'exit code 1: AssertionError',
                        'arguments': {'command': 'pytest -q', 'timeout': 120000}})]) == ['execution_error']
    assert ids([failed({'error': 'tests failed', 'state': {'task': 'Add a request deadline to the client'}},
                       kind='agent.failed')]) == ['execution_error']


def test_timeout_in_a_payload_key_is_not_a_timeout():
    assert ids([failed({'success': False, 'timeout_ms': 5000, 'error': 'connection refused'})]) == ['execution_error']


def test_stated_timeouts_are_still_found():
    events = [
        failed({'error': 'upstream timeout after 30s'}, seq=1),
        failed({'error': 'boom', 'error_type': 'APITimeoutError', 'success': False}, kind='llm.error', seq=2),
        failed({'exception': 'Request timed out.'}, kind='agent.error', seq=3),
        failed({'success': False, 'reason': 'deadline exceeded'}, kind='tool.after', seq=4),
        failed({'result': 'partial'}, seq=5, error={'type': 'TimeoutError', 'message': 'no reply', 'retryable': True}),
    ]
    report = diagnose(events)
    assert [h['id'] for h in report['hypotheses']] == ['timeout']
    assert report['hypotheses'][0]['evidence_seqs'] == [1, 2, 3, 4, 5]


def test_mixed_errors_split_between_timeout_and_execution_failure():
    events = [failed({'error': 'request timed out'}, seq=1),
              failed({'error': 'KeyError: id', 'result': 'retrying with a longer timeout'}, seq=2)]
    by_id = {h['id']: h['evidence_seqs'] for h in diagnose(events)['hypotheses']}
    assert by_id == {'timeout': [1], 'execution_error': [2]}
