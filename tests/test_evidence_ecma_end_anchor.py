"""Schema ``pattern`` and ``date-time`` checks end at the end of the string, as ECMA-262's ``$`` does.

Python's ``$`` also matches just before a final newline, so ``"0.1\\n"`` or a commit id with a
trailing newline used to pass ``validate_pack``; any ECMA-262 based validator (ajv and others)
rejects them.
"""
import copy
import json
from pathlib import Path

import pytest

from backend.evidence.pack import validate_pack, with_digest
from backend.evidence.validator import is_date_time, validate

EXAMPLES = Path(__file__).resolve().parent.parent / 'examples' / 'evidence'


def _sample(name):
    return json.loads((EXAMPLES / f'{name}.json').read_text(encoding='utf-8'))


def _set(pack, path, value):
    node = pack
    for key in path[:-1]:
        node = node[key]
    node[path[-1]] = value
    return pack


@pytest.mark.parametrize('path, value', [
    (('schema_version',), '0.1\n'),
    (('pack_id',), 'ep-2026-12-21-minimal\n'),
    (('created_at',), '2026-12-21T09:30:00Z\n'),
    (('change', 'head_commit'), '3f2b9c4d5e6f708192a3b4c5d6e7f8091a2b3c4d\n'),
])
def test_trailing_newline_fails_validation(path, value):
    pack = _set(copy.deepcopy(_sample('minimal')), path, value)
    errors = validate_pack(pack)
    assert errors, f'{".".join(path)} = {value!r} was accepted'
    assert validate_pack(with_digest(pack)), 'sealing must not make it valid'


def test_newline_version_cannot_skip_the_schema_hash_check():
    pack = copy.deepcopy(_sample('minimal'))
    pack['schema_version'] = '0.1\n'
    pack['schema_sha256'] = '0' * 64  # not the released 0.1 schema
    assert any('schema_version' in e for e in validate_pack(pack))


def test_newline_timestamps_cannot_hide_an_end_before_start():
    pack = _sample('full')
    session = pack['sessions'][0]
    session['started_at'], session['ended_at'] = '2026-12-21T10:00:00Z\n', '2026-12-21T09:00:00Z\n'
    errors = validate_pack(pack)
    assert any('started_at' in e for e in errors) and any('ended_at' in e for e in errors)


@pytest.mark.parametrize('value', ['2026-12-21T09:30:00Z\n', '2026-12-21T09:30:00+05:30\n'])
def test_date_time_rejects_a_trailing_newline(value):
    assert not is_date_time(value)


@pytest.mark.parametrize('pattern, expected', [
    ('^[0-9a-f]{64}$', r'^[0-9a-f]{64}\Z'),
    ('^(a|b)$', r'^(a|b)\Z'),
    (r'^\$[0-9]+$', r'^\$[0-9]+\Z'),      # an escaped dollar stays literal
    ('^[$]+$', r'^[$]+\Z'),               # a dollar inside a class stays literal
    ('^[]$]$', r'^[]$]\Z'),               # Python reads a leading ] as a class member
    ('^[^]$]x$', r'^[^]$]x\Z'),
    (r'^[\]$]$', r'^[\]$]\Z'),
    ('^x-', '^x-'),                       # no anchor, nothing to change
])
def test_ecma_to_python(pattern, expected):
    from backend.evidence.validator import ecma_to_python  # new in this fix; imported here so the other tests run on main
    assert ecma_to_python(pattern) == expected


def test_pattern_keyword_and_pattern_properties_use_ecma_anchors():
    assert validate('abc\n', {'type': 'string', 'pattern': '^[a-z]+$'})
    assert validate('abc', {'type': 'string', 'pattern': '^[a-z]+$'}) == []
    assert validate('$', {'type': 'string', 'pattern': r'^\$$'}) == []
    schema = {'type': 'object', 'patternProperties': {'^x-[a-z]+$': True}, 'additionalProperties': False}
    assert validate({'x-note': 1}, schema) == []
    assert validate({'x-note\n': 1}, schema)


@pytest.mark.parametrize('name', ['minimal', 'full'])
def test_valid_samples_stay_valid(name):
    assert validate_pack(_sample(name)) == []
