"""OTLP/JSON exporters may emit null for unset fields; the advisor's span converter must not crash on them."""
from backend.advisor.otel import spans_to_sessions


def _export(*spans):
    return {'resourceSpans': [{'scopeSpans': [{'spans': list(spans)}]}]}


def _chat(**fields):
    span = {'traceId': 't1', 'spanId': 's1', 'name': 'chat m',
            'attributes': [{'key': 'gen_ai.operation.name', 'value': {'stringValue': 'chat'}}]}
    span.update(fields)
    return span


def test_null_timestamps_do_not_crash():
    (session,) = spans_to_sessions(_export(_chat(startTimeUnixNano=None, endTimeUnixNano=None)))
    before, after = session['events']
    assert before['ts'] == after['ts'] == 0
    assert after['payload']['duration_ms'] == 0


def test_null_end_uses_start():
    (session,) = spans_to_sessions(_export(_chat(startTimeUnixNano='2000000000', endTimeUnixNano=None)))
    before, after = session['events']
    assert before['ts'] == after['ts'] == 2.0
    assert after['payload']['duration_ms'] == 0


def test_null_start_uses_end_not_epoch():
    (session,) = spans_to_sessions(_export(_chat(startTimeUnixNano=None, endTimeUnixNano='3000000000')))
    before, after = session['events']
    assert before['ts'] == after['ts'] == 3.0
    assert after['payload']['duration_ms'] == 0


def test_numeric_and_string_timestamps_agree():
    (as_str,) = spans_to_sessions(_export(_chat(startTimeUnixNano='1000000000', endTimeUnixNano='1500000000')))
    (as_int,) = spans_to_sessions(_export(_chat(startTimeUnixNano=1000000000, endTimeUnixNano=1500000000)))
    assert [e['ts'] for e in as_str['events']] == [e['ts'] for e in as_int['events']] == [1.0, 1.5]
    assert as_str['events'][1]['payload']['duration_ms'] == 500.0


def test_malformed_timestamp_is_treated_as_missing():
    (session,) = spans_to_sessions(_export(_chat(startTimeUnixNano='soon', endTimeUnixNano='4000000000')))
    assert [e['ts'] for e in session['events']] == [4.0, 4.0]


def test_null_int_attribute_is_missing_not_a_crash():
    span = _chat(startTimeUnixNano='1000000000', endTimeUnixNano='2000000000')
    span['attributes'] += [{'key': 'gen_ai.usage.input_tokens', 'value': {'intValue': None}},
                           {'key': 'gen_ai.usage.output_tokens', 'value': {'intValue': '7'}}]
    (session,) = spans_to_sessions(_export(span))
    usage = session['events'][1]['payload']['usage']
    assert usage['input_tokens'] is None
    assert usage['output_tokens'] == 7
