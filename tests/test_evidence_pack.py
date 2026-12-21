"""Evidence Pack schema v0: pinned schema, sample packs, the bundled validator and the CLI."""
import copy
import hashlib
import json
import re
from pathlib import Path

import pytest

from backend import cli
from backend.evidence import (
    RELEASED_SCHEMAS,
    SCHEMA_PATH,
    SCHEMA_SHA256,
    SCHEMA_VERSION,
    SUPPORTED_KEYWORDS,
    PackError,
    SchemaError,
    canonical_bytes,
    check_schema,
    load_pack,
    load_schema,
    pack_digest,
    parse_pack,
    validate,
    validate_pack,
    with_digest,
)
from backend.evidence.__main__ import main as evidence_cli
from backend.evidence.validator import is_date_time

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / 'examples' / 'evidence'
DOC = ROOT / 'docs' / 'evidence-pack.md'
# Second pin, independent of backend/evidence/pack.py: changing the schema means changing both on purpose.
PINNED = 'f00331d7109956789a37ef15a982ac54588619acc63f61f79fd150bc86f6c4ac'
SHA = 'a' * 64
COMMIT = '3f2b9c4d5e6f708192a3b4c5d6e7f8091a2b3c4d'


@pytest.fixture(scope='module')
def schema():
    return load_schema()


def sample(name):
    return load_pack(SAMPLES / f'{name}.json')


def minimal(**extra):
    pack = sample('minimal')
    pack.update(extra)
    return pack


# --- schema pin ---------------------------------------------------------------------------------------------------

def test_schema_bytes_match_both_pins():
    actual = hashlib.sha256(SCHEMA_PATH.read_bytes()).hexdigest()
    assert actual == SCHEMA_SHA256 == PINNED
    assert RELEASED_SCHEMAS[SCHEMA_VERSION] == SCHEMA_SHA256


def test_edited_schema_is_refused(tmp_path):
    edited = tmp_path / 'v0.json'
    edited.write_bytes(SCHEMA_PATH.read_bytes().replace(b'"maxLength": 4000', b'"maxLength": 4001'))
    with pytest.raises(PackError, match='pinned'):
        load_schema(edited)
    assert load_schema(edited, expected_sha256=None)['$defs']['text']['maxLength'] == 4001


def test_schema_is_draft_2020_12_within_the_supported_subset(schema):
    assert schema['$schema'] == 'https://json-schema.org/draft/2020-12/schema'
    check_schema(schema)
    used = set()

    def walk(node):
        if isinstance(node, dict):
            used.update(node)
            for key in ('properties', 'patternProperties', '$defs'):
                for sub in (node.get(key) or {}).values():
                    walk(sub)
            for key in ('items', 'additionalProperties'):
                walk(node.get(key))
    walk(schema)
    assert used <= SUPPORTED_KEYWORDS


def test_current_version_matches_schema_pattern(schema):
    pattern = schema['properties']['schema_version']['pattern']
    assert re.search(pattern, SCHEMA_VERSION)
    for bad in ('1.0', '0', '0.01', 'v0.1', '0.1.0'):
        assert not re.search(pattern, bad)


@pytest.mark.parametrize('bad, message', [
    ({'type': 'object', 'oneOf': []}, 'unsupported keyword'),
    ({'type': 'string', 'format': 'email'}, 'unsupported format'),
    ({'$ref': '#/$defs/missing'}, 'does not resolve'),
    ({'$ref': 'https://example.com/s.json'}, 'only local'),
    ({'type': 'text'}, 'unknown type'),
    ({'properties': {'a': 3}}, 'must be an object'),
])
def test_check_schema_refuses_what_it_cannot_honour(bad, message):
    with pytest.raises(SchemaError, match=message):
        check_schema(bad)


# --- samples --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('name', ['minimal', 'full'])
def test_valid_samples(name, schema):
    assert validate_pack(sample(name), schema) == []


def test_full_sample_uses_every_top_level_section(schema):
    assert set(sample('full')) == set(schema['properties']) | {'x-example-note'}


def test_invalid_schema_sample_lists_every_problem(schema):
    errors = validate_pack(sample('invalid-schema'), schema)
    assert errors == [
        '$.created_at: "2026-12-21 09:30" does not match ' + schema['$defs']['timestamp']['pattern'],
        '$.created_at: "2026-12-21 09:30" is not an RFC 3339 date-time',
        "$.change: missing required property 'head_commit'",
        '$.change.files[0].change_type: "edited" is not one of "added", "modified", "deleted", "renamed"',
        '$.change.files[0].asil: "E" is not one of "QM", "A", "B", "C", "D"',
        "$.agent: unexpected property 'temperature'",
        '$.verification[0].passed: expected boolean, got "yes"',
    ]


def test_tampered_sample_fails_only_on_integrity(schema):
    errors = validate_pack(sample('invalid-tampered'), schema)
    assert len(errors) == 1 and errors[0].startswith('$.integrity.content_sha256: does not match')
    tampered = sample('invalid-tampered')
    tampered['safety_context']['asil'] = 'B'
    assert validate_pack(tampered, schema) == []


def test_validation_is_deterministic(schema):
    pack = sample('invalid-schema')
    assert validate_pack(pack, schema) == validate_pack(copy.deepcopy(pack), schema)


# --- digest ---------------------------------------------------------------------------------------------------------

def test_digest_ignores_key_order_whitespace_and_integrity():
    pack = sample('full')
    reordered = parse_pack(json.dumps(dict(reversed(list(pack.items()))), indent=7))
    assert pack_digest(pack) == pack_digest(reordered) == pack['integrity']['content_sha256']
    pack['integrity']['previous_pack_sha256'] = SHA
    assert pack_digest(pack) == pack['integrity']['content_sha256']


def test_with_digest_seals_a_copy(schema):
    pack = minimal()
    sealed = with_digest(pack)
    assert 'integrity' not in pack
    assert sealed['integrity'] == {'canonicalization': 'agent-tracer-c14n-v0', 'content_sha256': pack_digest(pack)}
    assert validate_pack(sealed, schema) == []
    sealed['agent']['model'] = 'other'
    assert any('changed after it was sealed' in e for e in validate_pack(sealed, schema))


def test_digest_covers_unicode_without_escaping():
    a = with_digest(minimal(**{'x-note': 'Bremsmoment überprüft'}))
    assert 'überprüft'.encode('utf-8') in canonical_bytes(a)
    b = with_digest(minimal(**{'x-note': 'Bremsmoment uberpruft'}))
    assert a['integrity']['content_sha256'] != b['integrity']['content_sha256']


def test_nan_cannot_be_sealed(schema):
    pack = minimal(**{'x-score': float('nan')})
    pack['integrity'] = {'canonicalization': 'agent-tracer-c14n-v0', 'content_sha256': SHA}
    assert any('cannot be canonicalized' in e for e in validate_pack(pack, schema))


# --- extension and forward compatibility ----------------------------------------------------------------------------

def test_x_keys_are_allowed_on_every_object(schema):
    pack = sample('full')
    del pack['integrity']

    def tag(node):
        if isinstance(node, dict):
            for value in list(node.values()):
                tag(value)
            node['x-producer'] = {'anything': [1, None]}
        elif isinstance(node, list):
            for value in node:
                tag(value)
    tag(pack)
    assert validate_pack(pack, schema) == []


def test_unknown_non_extension_keys_are_rejected_everywhere(schema):
    pack = sample('full')
    pack['trajectory']['edits'][0]['colour'] = 'red'
    pack['checks'][0]['findigns'] = []
    del pack['integrity']
    assert validate_pack(pack, schema) == ["$.trajectory.edits[0]: unexpected property 'colour'",
                                           "$.checks[0]: unexpected property 'findigns'"]


def test_newer_minor_version_is_reported_once(schema):
    errors = validate_pack(minimal(schema_version='0.7', **{'new_field_from_0_7': True}), schema)
    assert errors == ['$.schema_version: pack is written for schema 0.7; this agent-tracer reads up to 0.1']


@pytest.mark.parametrize('version', ['1.0', '0', 'zero', '0.x'])
def test_other_versions_fail_the_schema(version, schema):
    errors = validate_pack(minimal(schema_version=version), schema)
    assert len(errors) == 1 and errors[0].startswith('$.schema_version:') and 'does not match' in errors[0]


def test_schema_sha256_must_name_the_released_schema(schema):
    assert validate_pack(minimal(schema_sha256=SCHEMA_SHA256), schema) == []
    errors = validate_pack(minimal(schema_sha256=SHA), schema)
    assert errors == [f'$.schema_sha256: {SHA[:16]}… is not the released schema 0.1 ({SCHEMA_SHA256[:16]}…)']


# --- consistency rules ----------------------------------------------------------------------------------------------

def trajectory(**lists):
    return minimal(trajectory=lists)


def test_seq_is_unique_within_each_list(schema):
    pack = trajectory(tool_calls=[{'seq': 1, 'tool': 'Bash', 'status': 'ok'},
                                  {'seq': 1, 'tool': 'Read', 'status': 'ok'}])
    assert validate_pack(pack, schema) == ['$.trajectory.tool_calls[1].seq: 1 repeats $.trajectory.tool_calls[0].seq']
    pack = minimal(verification=[{'seq': 4, 'type': 'unit_test', 'passed': True, 'source': 'recorded'},
                                 {'seq': 4, 'type': 'lint', 'passed': True, 'source': 'recorded'}])
    assert validate_pack(pack, schema) == ['$.verification[1].seq: 4 repeats $.verification[0].seq']


def test_edit_and_verification_may_share_a_tool_call_seq_but_a_prompt_may_not(schema):
    pack = trajectory(tool_calls=[{'seq': 2, 'tool': 'Edit', 'status': 'ok'}],
                      edits=[{'seq': 2, 'path': 'a.c', 'operation': 'modify'}])
    assert validate_pack(pack, schema) == []
    pack['trajectory']['prompts'] = [{'seq': 2, 'role': 'user', 'sha256': SHA}]
    assert validate_pack(pack, schema) == [
        '$.trajectory.prompts[0].seq: 2 is also used by a tool call, edit or verification run']


@pytest.mark.parametrize('seq', [-1, 1.5, True, '3'])
def test_seq_must_be_a_non_negative_integer(seq, schema):
    errors = validate_pack(trajectory(edits=[{'seq': seq, 'path': 'a.c', 'operation': 'modify'}]), schema)
    assert errors and all(e.startswith('$.trajectory.edits[0].seq:') for e in errors)


def test_integral_float_seq_counts_as_integer(schema):
    assert validate_pack(trajectory(edits=[{'seq': 3.0, 'path': 'a.c', 'operation': 'modify'}]), schema) == []


def test_end_before_start_is_rejected_with_offsets_compared_in_utc(schema):
    ok = {'session_id': 's', 'source': 'manual', 'started_at': '2026-12-21T10:00:00+02:00',
          'ended_at': '2026-12-21T08:30:00Z'}
    assert validate_pack(minimal(sessions=[ok]), schema) == []
    bad = dict(ok, ended_at='2026-12-21T07:59:59.999999999Z')
    assert validate_pack(minimal(sessions=[bad]), schema) == ['$.sessions[0].ended_at: is earlier than started_at']
    run = {'type': 'build', 'passed': True, 'source': 'ci', 'started_at': '2026-12-21T10:00:00.5Z',
           'finished_at': '2026-12-21T10:00:00.25Z'}
    assert validate_pack(minimal(verification=[run]), schema) == [
        '$.verification[0].finished_at: is earlier than started_at']


def test_renamed_files_need_previous_path_and_paths_are_unique(schema):
    change = dict(sample('minimal')['change'], files=[
        {'path': 'b.c', 'change_type': 'renamed'},
        {'path': 'c.c', 'change_type': 'renamed', 'previous_path': 'a.c'},
        {'path': 'c.c', 'change_type': 'modified'},
    ])
    assert validate_pack(minimal(change=change), schema) == [
        '$.change.files[0]: a renamed file needs previous_path',
        "$.change.files[2].path: 'c.c' is listed twice (first at [1])"]


@pytest.mark.parametrize('field, value', [
    ('head_commit', COMMIT[:12]),         # abbreviated IDs are ambiguous
    ('head_commit', COMMIT.upper()),
    ('base_commit', 'z' * 40),
])
def test_commit_ids_are_full_lowercase_hex(field, value, schema):
    change = dict(sample('minimal')['change'], **{field: value})
    errors = validate_pack(minimal(change=change), schema)
    assert errors and errors[0].startswith(f'$.change.{field}:')


def test_sha256_repositories_are_accepted(schema):
    change = dict(sample('minimal')['change'], head_commit='b' * 64)
    assert validate_pack(minimal(change=change), schema) == []


@pytest.mark.parametrize('pack_id', ['', '-leading-dash', 'has space', 'x' * 129])
def test_pack_id_shape(pack_id, schema):
    assert validate_pack(minimal(pack_id=pack_id), schema)[0].startswith('$.pack_id:')


def test_coverage_is_a_ratio(schema):
    run = {'type': 'coverage', 'passed': True, 'source': 'ci',
           'coverage': {'statement': 1.0, 'branch': 0, 'mcdc': 1.2}}
    assert validate_pack(minimal(verification=[run]), schema) == [
        '$.verification[0].coverage.mcdc: 1.2 is greater than 1']


def test_duplicate_requirement_ids_in_one_list_are_rejected(schema):
    pack = trajectory(edits=[{'seq': 0, 'path': 'a.c', 'operation': 'modify', 'requirement_ids': ['SWR-1', 'SWR-1']}])
    assert validate_pack(pack, schema) == ['$.trajectory.edits[0].requirement_ids[1]: duplicates an earlier item']


def test_previous_pack_may_be_null_or_a_digest(schema):
    for previous in (None, SHA):
        sealed = with_digest(minimal())
        sealed['integrity']['previous_pack_sha256'] = previous
        assert validate_pack(sealed, schema) == []
    sealed['integrity']['previous_pack_sha256'] = 'abc'
    assert validate_pack(sealed, schema) == ['$.integrity.previous_pack_sha256: "abc" does not match ^[0-9a-f]{64}$']


def test_non_object_pack(schema):
    assert validate_pack([], schema) == ['$: expected object, got []']


# --- parsing --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('text, message', [
    ('{"a": 1, "a": 2}', 'duplicate key'),
    ('{"a": NaN}', 'NaN is not valid JSON'),
    ('{"a": -Infinity}', 'Infinity is not valid JSON'),
    ('[1]', 'must be a JSON object'),
    ('{"a": ', 'not valid JSON'),
])
def test_parse_pack_is_strict(text, message):
    with pytest.raises(PackError, match=message):
        parse_pack(text)


def test_load_pack_reports_unreadable_files(tmp_path):
    with pytest.raises(PackError, match='cannot read'):
        load_pack(tmp_path / 'missing.json')
    (tmp_path / 'latin1.json').write_bytes(b'{"a": "\xff"}')
    with pytest.raises(PackError, match='cannot read'):
        load_pack(tmp_path / 'latin1.json')


# --- validator subset -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize('value, ok', [
    ('2026-12-21T09:30:00Z', True), ('2026-12-21T09:30:00.123456789+05:30', True), ('2024-02-29T00:00:00Z', True),
    ('2026-12-21t09:30:00z', True), ('2026-12-31T23:59:60Z', True),
    ('2023-02-29T00:00:00Z', False), ('2026-13-01T00:00:00Z', False), ('2026-12-21T24:00:00Z', False),
    ('2026-12-21T09:30:00+24:00', False), ('2026-12-21T09:30:00', False), ('2026-12-21', False),
    ('2026-12-21T09:30:61Z', False),
])
def test_date_time(value, ok):
    assert is_date_time(value) is ok


@pytest.mark.parametrize('instance, schema_, ok', [
    (True, {'type': 'integer'}, False),
    (1, {'type': 'boolean'}, False),
    (2.0, {'type': 'integer'}, True),
    (float('inf'), {'type': 'number'}, False),
    (None, {'type': ['string', 'null']}, True),
    (1, {'enum': [True]}, False),
    (True, {'const': True}, True),
    (1.0, {'const': 1}, True),
    ([{'a': 1}, {'a': 1.0}], {'uniqueItems': True}, False),  # JSON equality: 1 == 1.0
    ([1, True], {'uniqueItems': True}, True),                 # but true is not 1
    ('é', {'maxLength': 1}, True),
    ({'x-a': 1}, {'patternProperties': {'^x-': True}, 'additionalProperties': False}, True),
    ({'b': 1}, {'properties': {'a': {}}, 'additionalProperties': {'type': 'string'}}, False),
    ({'a': 5}, {'properties': {'a': False}}, False),
    ({'a': 5}, {'properties': {'a': True}}, True),
])
def test_validator_keywords(instance, schema_, ok):
    assert (validate(instance, schema_) == []) is ok


def test_validator_matches_jsonschema_when_installed(schema):
    jsonschema = pytest.importorskip('jsonschema')
    reference = jsonschema.Draft202012Validator(schema)
    jsonschema.Draft202012Validator.check_schema(schema)
    packs = [sample('minimal'), sample('full'), sample('invalid-schema')]
    broken = sample('full')
    broken['reviews'][0]['decision'] = 'lgtm'
    packs.append(broken)
    for pack in packs:
        body = {k: v for k, v in pack.items() if k != 'integrity'}  # integrity digests are outside the schema
        ours = [e for e in validate(body, schema) if 'RFC 3339' not in e]  # jsonschema treats format as annotation
        theirs = list(reference.iter_errors(body))
        assert bool(ours) == bool(theirs)
        assert len(ours) == len(theirs)


# --- CLI ------------------------------------------------------------------------------------------------------------

def test_cli_validate_exit_codes(capsys, tmp_path):
    assert evidence_cli(['validate', str(SAMPLES / 'minimal.json'), str(SAMPLES / 'full.json')]) == 0
    assert 'valid (evidence pack schema 0.1)' in capsys.readouterr().out
    assert evidence_cli(['validate', str(SAMPLES / 'minimal.json'), str(SAMPLES / 'invalid-schema.json')]) == 1
    out = capsys.readouterr().out
    assert 'invalid, 7 problem(s)' in out and "  $.agent: unexpected property 'temperature'" in out
    (tmp_path / 'broken.json').write_text('{', encoding='utf-8')
    assert evidence_cli(['validate', str(SAMPLES / 'invalid-schema.json'), str(tmp_path / 'broken.json')]) == 2
    assert 'unreadable' in capsys.readouterr().out


def test_cli_validate_json(capsys):
    assert evidence_cli(['validate', '--format', 'json', str(SAMPLES / 'invalid-tampered.json')]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result['schema_sha256'] == SCHEMA_SHA256
    assert result['results'][0]['valid'] is False and len(result['results'][0]['errors']) == 1


def test_cli_schema(capsys):
    assert evidence_cli(['schema']) == 0
    assert SCHEMA_SHA256 in capsys.readouterr().out
    assert evidence_cli(['schema', '--print']) == 0
    assert json.loads(capsys.readouterr().out) == load_schema()


def test_cli_digest_seals_a_pack(capsys, tmp_path):
    out = tmp_path / 'sealed.json'
    assert evidence_cli(['digest', str(SAMPLES / 'minimal.json'), '-o', str(out)]) == 0
    digest = capsys.readouterr().out.strip()
    assert digest == pack_digest(sample('minimal'))
    assert validate_pack(load_pack(out)) == [] and load_pack(out)['integrity']['content_sha256'] == digest
    assert evidence_cli(['digest', str(tmp_path / 'missing.json')]) == 2


def test_cli_refuses_a_schema_that_fails_its_pin(capsys, monkeypatch, tmp_path):
    import backend.evidence.__main__ as module
    edited = tmp_path / 'v0.json'
    edited.write_text('{}', encoding='utf-8')
    monkeypatch.setattr(module, 'load_schema', lambda: load_schema(edited))
    assert evidence_cli(['validate', str(SAMPLES / 'minimal.json')]) == 2
    assert evidence_cli(['schema']) == 2
    assert 'pinned' in capsys.readouterr().err


def test_agent_tracer_evidence_subcommand(capsys):
    assert cli.main(['evidence', 'validate', str(SAMPLES / 'full.json')]) == 0
    assert 'full.json: valid' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(['evidence', '--help'])
    assert 'agent-tracer evidence' in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(['--help'])
    assert 'evidence' in capsys.readouterr().out


# --- docs -----------------------------------------------------------------------------------------------------------

def test_doc_maps_every_top_level_field_to_a_work_product(schema):
    text = DOC.read_text(encoding='utf-8')
    table = text.split('## Field to work-product mapping', 1)[1].split('\n## ', 1)[0]
    mapped = set(re.findall(r'^\| `([a-z0-9_]+)', table, flags=re.M))
    assert set(schema['properties']) <= mapped
    assert 'does not certify' in text and SCHEMA_SHA256 in text
