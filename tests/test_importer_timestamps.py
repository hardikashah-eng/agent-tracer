"""Importer timestamps do not depend on the importing machine's time zone or Python version.

A log line whose timestamp has no UTC offset used to be read as the machine's local time, so the
same file imported eight hours apart on a laptop in Shanghai and a CI runner in UTC. Naive
timestamps are now read as UTC. Fractional seconds and offset spellings that Python 3.10's
``fromisoformat`` rejects (but 3.11+ accepts) are normalised so both versions agree.
"""
import json
import os
import time
from pathlib import Path

import pytest

from backend.importers import claude_code, codex
from backend.importers.common import parse_ts

FIXTURES = Path(__file__).parent / 'fixtures' / 'coding_agents'
UTC_10AM = 1796119200.0  # 2026-12-01T10:00:00Z

# POSIX TZ strings need no tz database: "XXX-08" is UTC+8 and "YYY+05" is UTC-5.
ZONES = ['XXX-08', 'YYY+05']

pytestmark = pytest.mark.skipif(not hasattr(time, 'tzset'), reason='time.tzset is POSIX-only')


@pytest.fixture(params=ZONES)
def local_zone(request):
    """Run the test with the process in a non-UTC local zone, then restore the old zone."""
    old = os.environ.get('TZ')
    os.environ['TZ'] = request.param
    time.tzset()
    try:
        yield request.param
    finally:
        if old is None:
            os.environ.pop('TZ', None)
        else:
            os.environ['TZ'] = old
        time.tzset()


def test_naive_timestamp_is_utc_in_any_local_zone(local_zone):
    assert time.timezone != 0  # the fixture really moved us off UTC
    assert parse_ts('2026-12-01T10:00:00') == UTC_10AM
    assert parse_ts('2026-12-01T10:00:00.250') == UTC_10AM + 0.25
    assert parse_ts('2026-12-01 10:00:00') == UTC_10AM
    assert parse_ts('2026-12-01T10:00:00') == parse_ts('2026-12-01T10:00:00Z')


def test_explicit_offsets_are_still_honoured(local_zone):
    assert parse_ts('2026-12-01T10:00:00Z') == UTC_10AM
    assert parse_ts('2026-12-01T10:00:00z') == UTC_10AM
    assert parse_ts('2026-12-01T18:00:00+08:00') == UTC_10AM
    assert parse_ts('2026-12-01T05:00:00-05:00') == UTC_10AM
    assert parse_ts('2026-12-01T15:30:00+0530') == UTC_10AM


def test_fraction_digits_parse_the_same_on_every_python():
    # Python 3.10 only accepts 3 or 6 fractional digits; Go and Rust loggers write 9.
    assert parse_ts('2026-12-01T10:00:00.123456789Z') == parse_ts('2026-12-01T10:00:00.123456Z')
    assert parse_ts('2026-12-01T10:00:00.5Z') == UTC_10AM + 0.5
    assert parse_ts('2026-12-01T10:00:00.12345Z') == pytest.approx(UTC_10AM + 0.12345)
    assert parse_ts('2026-12-01T10:00:00,5Z') == UTC_10AM + 0.5


def test_invalid_values_still_return_none(local_zone):
    for value in (None, '', '   ', 'nope', '2026-13-01T10:00:00', '2026-12-01T25:00:00Z', 17, '0000-01-01T00:00:00'):
        assert parse_ts(value) is None


def _rewrite(src, dst, strip_zone):
    """Copy a fixture, dropping the trailing Z from every timestamp; keep non-JSON lines as they are."""
    out = []
    for line in src.read_text().splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            out.append(line)
            continue
        for holder in (row, row.get('payload') if isinstance(row, dict) else None):
            if strip_zone and isinstance(holder, dict) and isinstance(holder.get('timestamp'), str):
                holder['timestamp'] = holder['timestamp'].rstrip('Z')
        out.append(json.dumps(row))
    dst.write_text('\n'.join(out))
    return dst


@pytest.mark.parametrize('module,fixture', [(claude_code, 'claude_session.jsonl'), (codex, 'codex_rollout.jsonl')])
def test_naive_log_imports_like_the_utc_log(local_zone, tmp_path, module, fixture):
    utc = module.parse(_rewrite(FIXTURES / fixture, tmp_path / 'utc.jsonl', strip_zone=False))
    naive = module.parse(_rewrite(FIXTURES / fixture, tmp_path / 'naive.jsonl', strip_zone=True))
    assert [e['ts'] for e in naive['events']] == [e['ts'] for e in utc['events']]
    assert [(e['kind'], e['call_id']) for e in naive['events']] == [(e['kind'], e['call_id']) for e in utc['events']]


def test_mixed_naive_and_utc_lines_keep_their_order(local_zone, tmp_path):
    """One line without an offset must not jump hours ahead of or behind its neighbours."""
    rows = [json.loads(line) for line in (FIXTURES / 'codex_rollout.jsonl').read_text().splitlines() if line.strip()]
    for row in rows[::2]:
        row['timestamp'] = row['timestamp'].rstrip('Z')
    path = tmp_path / 'mixed.jsonl'
    path.write_text('\n'.join(json.dumps(r) for r in rows))
    events = codex.parse(path)['events']
    stamps = [e['ts'] for e in events]
    assert stamps == sorted(stamps)
    assert max(stamps) - min(stamps) < 60
