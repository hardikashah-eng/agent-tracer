"""schema_version pre-check: odd digit strings get the schema's pattern error, never a crash or a "newer" claim."""
import json
from pathlib import Path

import pytest

from backend.evidence import load_pack, load_schema, validate_pack
from backend.evidence.__main__ import main as evidence_cli

SAMPLES = Path(__file__).resolve().parent.parent / 'examples' / 'evidence'


@pytest.fixture(scope='module')
def schema():
    return load_schema()


def minimal(**extra):
    pack = load_pack(SAMPLES / 'minimal.json')
    pack.update(extra)
    return pack


@pytest.mark.parametrize('version', ['0.\u00b2', '0.\u2460', '0.\u0662', '0.\uff12', '0.02', '0.' + '0' * 5000],
                         ids=['superscript-2', 'circled-1', 'arabic-indic-2', 'fullwidth-2', 'leading-zero', '5000-zeros'])
def test_malformed_minor_fails_the_schema_pattern(version, schema):
    # '²' and '①' made int() raise; '٢', '２' and '02' were reported as a newer schema and hid the real error;
    # 5000 zeros passed isdigit() and then hit Python's 4300-digit int() limit.
    errors = validate_pack(minimal(schema_version=version), schema)
    assert len(errors) == 1 and errors[0].startswith('$.schema_version:') and 'does not match' in errors[0]


def test_very_long_newer_minor_is_still_reported_as_newer(schema):
    version = '0.' + '9' * 5000
    errors = validate_pack(minimal(schema_version=version), schema)
    assert errors == [f'$.schema_version: pack is written for schema {version}; this agent-tracer reads up to 0.1']


@pytest.mark.parametrize('version', ['0.0', '0.1'])
def test_released_or_older_minor_is_not_newer(version, schema):
    errors = validate_pack(minimal(schema_version=version), schema)
    assert not any('is written for schema' in e for e in errors)


def test_cli_reports_a_bad_version_instead_of_crashing(tmp_path, capsys):
    bad = tmp_path / 'bad.json'
    bad.write_text(json.dumps(minimal(schema_version='0.\u00b2')), encoding='utf-8')
    good = SAMPLES / 'minimal.json'
    assert evidence_cli(['validate', str(bad), str(good), '--format', 'json']) == 1
    results = json.loads(capsys.readouterr().out)['results']
    assert [r['valid'] for r in results] == [False, True]
    assert 'does not match' in results[0]['errors'][0]
