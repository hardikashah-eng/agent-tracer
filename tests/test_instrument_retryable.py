"""llm.error `retryable` matches what the OpenAI and Anthropic Python SDKs themselves retry."""
from types import SimpleNamespace as NS

import pytest

from backend.instrument.extract import error_payload


def api_error(status, headers=None):
    exc = type('APIStatusError', (Exception,), {})(f'Error code: {status}')
    exc.status_code = status
    if headers is not None:
        exc.response = NS(headers=headers)
    return exc


@pytest.mark.parametrize('status', [408, 409])
def test_request_and_lock_timeouts_are_retryable(status):
    # Both SDKs retry 408 (request timeout) and 409 (lock timeout); main reported them as not retryable.
    for provider in ('openai', 'anthropic'):
        payload = error_payload(provider, api_error(status))
        assert payload['status_code'] == status and payload['retryable'] is True


@pytest.mark.parametrize('status,expected', [(400, False), (401, False), (404, False), (422, False),
                                             (429, True), (500, True), (529, True)])
def test_other_statuses_keep_their_classification(status, expected):
    assert error_payload('openai', api_error(status))['retryable'] is expected


def test_x_should_retry_header_overrides_the_status():
    assert error_payload('openai', api_error(400, {'x-should-retry': 'true'}))['retryable'] is True
    assert error_payload('anthropic', api_error(503, {'x-should-retry': 'false'}))['retryable'] is False
    # Any other value is ignored, as the SDKs do.
    assert error_payload('openai', api_error(409, {'x-should-retry': 'maybe'}))['retryable'] is True
    assert error_payload('openai', api_error(400, {}))['retryable'] is False


def test_errors_without_a_status_are_unchanged():
    assert error_payload('openai', type('APIConnectionError', (Exception,), {})('down'))['retryable'] is True
    assert 'retryable' not in error_payload('openai', ValueError('bad argument'))
