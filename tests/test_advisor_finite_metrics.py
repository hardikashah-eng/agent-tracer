"""Harness Advisor: negative, NaN and infinite durations / token counts are treated as missing.

A trace with a corrupt figure (clock skew, a bad exporter, a JSON NaN) must not produce negative
latency buckets, negative token budgets, or a report that is not strict JSON.
"""
import json
import math

import pytest

from backend.advisor import analyze_sessions
from backend.advisor.model import _num, build_trace, read_usage


def _session(sid, tool_payload=None, usage=None, llm_payload=None):
    tool_payload = {'result': 'ok', 'duration_ms': 100, 'upstream_ms': 20, **(tool_payload or {})}
    llm_payload = {'usage': usage or {'input_tokens': 1000, 'output_tokens': 10}, 'duration_ms': 500,
                   **(llm_payload or {})}
    events = [
        {'seq': 1, 'ts': 0.0, 'kind': 'agent.start', 'name': 'agent', 'payload': {'goal': 'x'}},
        {'seq': 2, 'ts': 0.0, 'kind': 'llm.before', 'name': 'model', 'call_id': 'l1', 'payload': {}},
        {'seq': 3, 'ts': 0.5, 'kind': 'llm.after', 'name': 'model', 'call_id': 'l1', 'payload': llm_payload},
        {'seq': 4, 'ts': 0.6, 'kind': 'tool.before', 'name': 'search', 'call_id': 't1',
         'payload': {'arguments': {'q': 1}}},
        {'seq': 5, 'ts': 0.7, 'kind': 'tool.after', 'name': 'search', 'call_id': 't1', 'payload': tool_payload},
        {'seq': 6, 'ts': 1.0, 'kind': 'agent.end', 'name': 'agent', 'payload': {}},
    ]
    return {'id': sid, 'events': events}


def _bad_numbers(obj, path=''):
    """Every non-finite or negative number anywhere in the report."""
    if isinstance(obj, dict):
        for k, v in obj.items():
            yield from _bad_numbers(v, f'{path}.{k}')
    elif isinstance(obj, (list, tuple)):
        for i, v in enumerate(obj):
            yield from _bad_numbers(v, f'{path}[{i}]')
    elif isinstance(obj, (int, float)) and not isinstance(obj, bool):
        if (isinstance(obj, float) and not math.isfinite(obj)) or obj < 0:
            yield path, obj


@pytest.mark.parametrize('value', [float('nan'), float('inf'), float('-inf'), -5000.0, -1])
def test_num_treats_corrupt_values_as_missing(value):
    assert _num(value) is None
    assert _num(value, 7) == 7  # falls through to the next alias, like backend/usage.py


def test_num_keeps_valid_values():
    assert _num(0) == 0
    assert _num(12.5) == 12.5
    assert _num(10 ** 400) == 10 ** 400  # huge ints must not raise OverflowError
    assert _num(True, 3) == 3


@pytest.mark.parametrize('bad', [float('nan'), float('inf'), -5000.0])
def test_corrupt_tool_duration_falls_back_to_timestamps(bad):
    trace = build_trace('a', _session('a', {'duration_ms': bad, 'upstream_ms': bad})['events'])
    call = trace.tool_calls[0]
    assert call.duration_ms == pytest.approx(100.0)  # (0.7 - 0.6) s from the event timestamps
    assert call.upstream_ms is None


def test_negative_usage_is_not_reported():
    usage = read_usage({'usage': {'input_tokens': -50000, 'prompt_tokens': 900, 'output_tokens': float('nan'),
                                  'cache_read_input_tokens': float('inf')}})
    assert usage == {'input': 900, 'output': None, 'cached': None}


@pytest.mark.parametrize('tool_payload,usage', [
    ({'duration_ms': float('nan')}, None),
    ({'duration_ms': float('inf'), 'upstream_ms': float('inf')}, None),
    ({'duration_ms': -5000.0, 'upstream_ms': -5000.0}, None),
    ({'result_tokens': -10, 'used_ratio': -0.5}, None),
    (None, {'input_tokens': -50000, 'output_tokens': -3, 'cached': float('nan')}),
])
def test_report_has_no_negative_or_non_finite_figures(tool_payload, usage):
    report = analyze_sessions([_session('a', tool_payload, usage), _session('b')])
    assert list(_bad_numbers(report)) == []
    json.dumps(report, allow_nan=False, default=str)  # strict JSON, as a JSON API response requires


def test_negative_duration_is_not_ranked_or_summed():
    report = analyze_sessions([_session('a', {'duration_ms': -5000.0, 'upstream_ms': -5000.0}), _session('b')])
    latency = report['summary']['latency_ms']
    assert latency['tool_upstream_ms'] >= 0
    tool = next(t for t in report['tools'] if t['tool'] == 'search')
    assert tool['avg_duration_ms'] == pytest.approx(100.0)
