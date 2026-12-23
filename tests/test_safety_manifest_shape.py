"""Manifest list fields must be lists: a bare string was iterated one character at a time."""
import json
from pathlib import Path

import pytest

from backend.safety import check_session, classify_path, load_manifest


def _brake(**fields):
    return {'components': [{'name': 'brake', 'asil': 'D', **fields}]}


@pytest.mark.parametrize('field', ['paths', 'test_paths'])
def test_component_pattern_string_is_rejected_with_component_and_field(field):
    comp = {'paths': ['src/brake/*'], field: 'src/brake/*'}
    with pytest.raises(ValueError) as exc:
        load_manifest(_brake(**comp))
    msg = str(exc.value)
    assert f'components[0] (brake).{field}' in msg
    assert 'list of strings' in msg and '["src/brake/*"]' in msg


def test_string_paths_no_longer_classify_every_file_at_the_component_asil():
    # On main the "*" character in "src/brake/*" matched docs/readme.md, so it was ASIL D.
    with pytest.raises(ValueError):
        load_manifest(_brake(paths='src/brake/*'))
    ok = load_manifest(_brake(paths=['src/brake/*']))
    assert classify_path('docs/readme.md', ok)['asil'] == 'QM'
    assert classify_path('src/brake/a.c', ok)['asil'] == 'D'


def test_test_path_patterns_string_is_rejected():
    # On main "tests/*" as a string made every path a test file through its "*".
    with pytest.raises(ValueError, match='test_path_patterns must be a list of strings'):
        load_manifest({'test_path_patterns': 'tests/*'})


def test_required_verification_string_is_rejected():
    # On main "unit_test" was iterated as 'u', 'n', 'i', ... and each letter became a missing verification.
    with pytest.raises(ValueError, match=r'asil_requirements\.B\.required_verification'):
        load_manifest({'asil_requirements': {'B': {'required_verification': 'unit_test'}}})


def test_approved_statuses_string_is_rejected():
    with pytest.raises(ValueError, match='approved_statuses must be a list of strings'):
        load_manifest({'approved_statuses': 'approved'})


@pytest.mark.parametrize('bad', [{'name': 'brake'}, 'brake'])
def test_components_must_be_a_list_of_objects(bad):
    with pytest.raises(ValueError, match='components'):
        load_manifest({'components': bad if isinstance(bad, dict) else [bad]})


def test_non_string_pattern_item_is_rejected():
    with pytest.raises(ValueError, match=r'components\[0\] \(brake\)\.paths'):
        load_manifest(_brake(paths=['src/brake/*', 3]))


def test_error_names_the_manifest_file(tmp_path):
    path = tmp_path / 'safety.json'
    path.write_text(json.dumps(_brake(paths='src/brake/*')), encoding='utf-8')
    with pytest.raises(ValueError, match='safety.json: components'):
        load_manifest(path)


@pytest.mark.parametrize('pattern', ['./src/brake/*', 'src\\brake\\*', '/src/brake/*'])
def test_component_patterns_are_normalised_like_edit_paths(pattern):
    manifest = load_manifest(_brake(paths=[pattern], test_paths=['.\\tests\\brake\\*']))
    assert classify_path('src/brake/a.c', manifest) == {'path': 'src/brake/a.c', 'component': 'brake',
                                                         'asil': 'D', 'is_test': False}
    assert classify_path('./tests/brake/t.c', manifest)['component'] == 'brake'


def test_empty_pattern_counts_as_no_pattern():
    with pytest.raises(ValueError, match='at least one path pattern'):
        load_manifest(_brake(paths=['']))


def test_valid_manifests_still_load_unchanged():
    raw = json.loads((Path(__file__).resolve().parents[1] / 'examples/safety/manifest.json').read_text(encoding='utf-8'))
    manifest = load_manifest(raw)
    assert [c['paths'] for c in manifest['components']] == [c['paths'] for c in raw['components']]
    assert load_manifest()['test_path_patterns'] == load_manifest(None)['test_path_patterns']


def test_check_session_rejects_a_string_pattern_manifest():
    session = {'id': 's', 'events': [{'seq': 1, 'kind': 'file.edit', 'name': 'edit',
                                      'payload': {'path': 'docs/readme.md', 'added': ['x'], 'removed': []}}]}
    with pytest.raises(ValueError, match=r'components\[0\] \(brake\)\.paths'):
        check_session(session, _brake(paths='src/brake/*'))
