"""cache_prefix_unstable must not claim "0% cache reads" when the provider never reported cache use.

A trace with no cache-read field (common for OTel GenAI spans and self-hosted models) has an
unknown cache ratio: the summary already shows n/a, so the detector must not turn that into a
"Stabilise the cached prompt prefix" recommendation. A provider that reports 0 cached tokens is
the real, actionable case and must still be flagged.
"""
from backend.advisor import analyze_sessions
from backend.advisor.otel import spans_to_sessions

CATALOG = {'tools': {'search': {'server': 'jira', 'definition_tokens': 1500}}}


def _session(cached_per_turn, input_tokens=2100):
    """One session, one LLM call per entry; None means the usage carried no cache field at all."""
    events, seq, ts = [], 0, 1000.0
    for i, cached in enumerate(cached_per_turn):
        usage = {'input_tokens': input_tokens, 'output_tokens': 10}
        if cached is not None:
            usage['cache_read_input_tokens'] = cached
        for kind, payload in (('llm.before', {}), ('llm.after', {'output': 'ok', 'usage': usage})):
            seq += 1
            ts += 1.0
            events.append({'seq': seq, 'ts': ts, 'kind': kind, 'name': 'model', 'call_id': f'l{i}', 'payload': payload})
    return {'id': 's1', 'events': events}


def _cache_findings(report):
    return [f for f in report['findings'] if f['detector'] == 'cache_prefix_unstable']


def _cache_recs(report):
    return [r for r in report['recommendations'] if r['detector'] == 'cache_prefix_unstable']


def test_no_cache_field_reported_gives_no_cache_finding():
    report = analyze_sessions([_session([None] * 5)], catalog=CATALOG)
    assert report['summary']['cache_read_ratio'] is None
    assert _cache_findings(report) == []
    assert _cache_recs(report) == []


def test_reported_zero_cache_reads_is_still_flagged():
    report = analyze_sessions([_session([0] * 5)], catalog=CATALOG)
    findings = _cache_findings(report)
    assert len(findings) == 1
    assert findings[0]['metrics']['cache_read_ratio'] == 0.0
    assert 'Only 0% of input tokens were cache reads' in findings[0]['detail']
    assert _cache_recs(report)


def test_ratio_counts_only_turns_that_reported_cache_use():
    # One turn fully cached, three turns with no cache field: what is known is 100% cached.
    report = analyze_sessions([_session([2100, None, None, None])], catalog=CATALOG)
    assert _cache_findings(report) == []


def test_partially_reported_low_ratio_is_flagged_on_reported_turns_only():
    report = analyze_sessions([_session([0, 0, None, None, None])], catalog=CATALOG)
    findings = _cache_findings(report)
    assert len(findings) == 1
    assert findings[0]['metrics']['turns_with_cache_data'] == 2
    assert findings[0]['metrics']['turns'] == 5


def _otel_sessions(cache_attr):
    spans = []
    for i in range(5):
        attrs = {'gen_ai.operation.name': 'chat', 'gen_ai.usage.input_tokens': 2100, 'gen_ai.usage.output_tokens': 10}
        if cache_attr is not None:
            attrs['gen_ai.usage.cache_read.input_tokens'] = cache_attr
        spans.append({'traceId': 'trace1', 'spanId': f'c{i}', 'name': 'chat model',
                      'startTimeUnixNano': str(int((2 * i) * 1e9)), 'endTimeUnixNano': str(int((2 * i + 1) * 1e9)),
                      'status': {}, 'attributes': [{'key': k, 'value': {'intValue': v} if isinstance(v, int) else
                                                    {'stringValue': v}} for k, v in attrs.items()]})
    return spans_to_sessions({'resourceSpans': [{'scopeSpans': [{'spans': spans}]}]})


def test_otel_spans_without_cache_attribute_give_no_cache_finding():
    report = analyze_sessions(_otel_sessions(None), catalog=CATALOG)
    assert report['summary']['cache_read_ratio'] is None
    assert _cache_findings(report) == []


def test_otel_spans_reporting_zero_cache_reads_are_flagged():
    report = analyze_sessions(_otel_sessions(0), catalog=CATALOG)
    assert len(_cache_findings(report)) == 1
