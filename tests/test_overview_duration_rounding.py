"""format_duration picks its unit after rounding, and never prints a negative or crashes on a non-finite value.

Kept apart from test_overview.py, which needs FastAPI.
"""
import math

import pytest

from backend import overview as ov


@pytest.mark.parametrize('seconds,text', [
    (0.9996, '1.0s'),      # was 1000ms
    (0.9994, '999ms'),
    (59.96, '1m 00s'),     # was 60.0s
    (59.94, '59.9s'),
    (3599.7, '1h 00m'),
    (0, '0ms'),
    (None, '-'),
])
def test_unit_is_chosen_after_rounding(seconds, text):
    assert ov.format_duration(seconds) == text


@pytest.mark.parametrize('seconds', [-0.2, -3600])
def test_negative_duration_reads_zero(seconds):
    assert ov.format_duration(seconds) == '0ms'


@pytest.mark.parametrize('seconds', [math.nan, math.inf, -math.inf])
def test_non_finite_duration_reads_dash(seconds):
    assert ov.format_duration(seconds) == '-'


def test_table_age_for_session_stamped_ahead_of_this_clock():
    now = 1_700_000_000.0
    body = {'id': 'skewed', 'status': 'completed', 'events': [
        {'seq': 1, 'ts': now + 3600, 'kind': 'agent.start', 'name': 'a', 'payload': {}},
        {'seq': 2, 'ts': now + 3659.96, 'kind': 'agent.completed', 'name': 'a', 'payload': {}}]}
    report = ov.overview([body])
    row = report['sessions'][0]
    assert row['headline'] == 'Completed after 1m 00s: 0 model and 0 tool calls.'
    line = ov.to_table(report, now=now).splitlines()[1]
    assert '-3600000ms' not in line
    assert line.split()[2:4] == ['0ms', '1m']
