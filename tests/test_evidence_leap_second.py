"""Evidence Pack ordering checks must still run when a timestamp carries an RFC 3339 leap second.

The schema's ``date-time`` format accepts ``:60`` (RFC 3339 section 5.6), but ``datetime`` cannot
hold it. Before this fix ``_when`` turned such a timestamp into None and the start/end ordering
check was skipped, so an end that came before a leap-second start went unreported.
No FastAPI import: this runs where the API extras are not installed.
"""
import json
from pathlib import Path

import pytest

from backend.evidence import load_schema, validate_pack
from backend.evidence.pack import _when
from backend.evidence.validator import is_date_time

SAMPLES = Path(__file__).resolve().parent.parent / 'examples' / 'evidence'
LEAP = '2016-12-31T23:59:60Z'


@pytest.fixture(scope='module')
def schema():
    return load_schema()


def minimal(**extra):
    pack = json.loads((SAMPLES / 'minimal.json').read_text())
    pack.update(extra)
    return pack


def session(start, end):
    return {'session_id': 's', 'source': 'manual', 'started_at': start, 'ended_at': end}


def test_leap_second_is_a_schema_date_time():
    assert is_date_time(LEAP)


def test_end_before_a_leap_second_start_is_reported(schema):
    assert validate_pack(minimal(sessions=[session(LEAP, '2016-12-31T23:59:59.5Z')]), schema) == [
        '$.sessions[0].ended_at: is earlier than started_at']


def test_leap_second_end_before_start_is_reported(schema):
    run = {'type': 'build', 'passed': True, 'source': 'ci', 'started_at': '2017-01-01T00:00:00Z',
           'finished_at': '2016-12-31T23:59:60.9Z'}
    assert validate_pack(minimal(verification=[run]), schema) == [
        '$.verification[0].finished_at: is earlier than started_at']


def test_leap_second_with_an_offset_compares_in_utc(schema):
    # 15:59:60-08:00 is the same leap second as 23:59:60Z.
    bad = session('2016-12-31T15:59:60.5-08:00', '2016-12-31T23:59:60.25Z')
    assert validate_pack(minimal(sessions=[bad]), schema) == ['$.sessions[0].ended_at: is earlier than started_at']


@pytest.mark.parametrize('start,end', [
    ('2016-12-31T23:59:59.999999Z', LEAP),             # leap second follows all of :59
    (LEAP, '2017-01-01T00:00:00Z'),                    # and precedes the next minute
    ('2016-12-31T23:59:60.25Z', '2016-12-31T23:59:60.5Z'),  # two readings inside one leap second
    (LEAP, LEAP),
])
def test_ordered_leap_second_spans_pass(schema, start, end):
    assert validate_pack(minimal(sessions=[session(start, end)]), schema) == []


def test_when_orders_leap_second_between_neighbours():
    before, leap, later_leap, after = (_when(v) for v in (
        '2016-12-31T23:59:59.999999Z', LEAP, '2016-12-31T23:59:60.000001Z', '2017-01-01T00:00:00Z'))
    assert None not in (before, leap, later_leap, after)
    assert before < leap < later_leap < after


def test_non_date_time_still_has_no_key():
    assert _when('2016-12-31T23:59:61Z') is None
    assert _when(None) is None
