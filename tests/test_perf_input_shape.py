"""Malformed perf inputs exit 2 with the file and field named, instead of a traceback.

No FastAPI imports, so this runs without the web stack installed.
"""
import json

import pytest

from backend.perf.manifest import load_perf_manifest, load_profile
from backend.perf.plan import main as plan_cli

GOOD_MANIFEST = {'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': ['b1'], 'budgets': {'lat': 8.0}}]}
GOOD_PROFILE = {'tasks': {'brake': {'metrics': {'lat': 7.2}, 'functions': {'hot_fn': 0.4}}}}
ALLOC_DIFF = '+++ b/src/brake/a.c\n@@ -1 +1 @@ void hot_fn(void)\n+v.push_back(1);\n'


def _write(tmp_path, name, obj):
    path = tmp_path / name
    path.write_text(json.dumps(obj) if not isinstance(obj, str) else obj)
    return path


def _run(tmp_path, capsys, manifest=GOOD_MANIFEST, profile=GOOD_PROFILE, calibration=None):
    args = ['--diff', str(_write(tmp_path, 'c.diff', ALLOC_DIFF)),
            '--manifest', str(_write(tmp_path, 'manifest.json', manifest)),
            '--profile', str(_write(tmp_path, 'profile.json', profile))]
    if calibration is not None:
        args += ['--calibration', str(_write(tmp_path, 'cal.json', calibration))]
    capsys.readouterr()
    code = plan_cli(args)
    return code, capsys.readouterr()


@pytest.mark.parametrize('manifest, field', [
    ([{'name': 'brake', 'paths': ['src/brake']}], 'must be a JSON object'),
    ('"perf.json"', 'must be a JSON object'),
    ({'tasks': {'brake': {'paths': ['src/brake']}}}, 'tasks must be a list'),
    ({'tasks': ['brake']}, 'tasks[0] must be an object'),
    ({'tasks': [{'name': ['brake'], 'paths': ['src/brake']}]}, 'tasks[0].name'),
    ({'tasks': [{'name': 'brake', 'paths': 'src/brake'}]}, 'tasks[0].paths'),
    ({'tasks': [{'name': 'brake', 'paths': ['src/brake'], 'scenarios': 'b1'}]}, 'tasks[0].scenarios'),
    ({**GOOD_MANIFEST, 'tiers': {'medium': 'low', 'high': 0.6}}, 'tiers.medium'),
    ({**GOOD_MANIFEST, 'tiers': [0.3, 0.6]}, 'tiers must be an object'),
    ({**GOOD_MANIFEST, 'hot_share': '0.2'}, 'hot_share'),
    ({**GOOD_MANIFEST, 'hot_share': 0}, 'hot_share'),
    ({**GOOD_MANIFEST, 'repetitions': {'high': 'ten'}}, 'repetitions.high'),
    ({**GOOD_MANIFEST, 'smoke_scenarios': 'smoke'}, 'smoke_scenarios'),
])
def test_plan_cli_rejects_malformed_manifest(tmp_path, capsys, manifest, field):
    code, out = _run(tmp_path, capsys, manifest=manifest)
    assert code == 2
    assert out.out == ''
    assert 'manifest.json' in out.err and field in out.err


@pytest.mark.parametrize('profile, field', [
    ([], 'must be a JSON object'),
    ({'tasks': []}, 'tasks must be an object'),
    ({'tasks': {'brake': [7.2]}}, 'tasks.brake must be an object'),
    ({'tasks': {'brake': {'metrics': [7.2]}}}, 'tasks.brake.metrics'),
    ({'tasks': {'brake': {'functions': {'hot_fn': 'hot'}}}}, 'tasks.brake.functions.hot_fn'),
])
def test_plan_cli_rejects_malformed_profile(tmp_path, capsys, profile, field):
    code, out = _run(tmp_path, capsys, profile=profile)
    assert code == 2
    assert 'profile.json' in out.err and field in out.err


@pytest.mark.parametrize('calibration, field', [
    ([{'heap_alloc': 1}], 'must be a JSON object'),
    ({'patterns': [['heap_alloc', 1]]}, 'patterns must be an object'),
    ({'patterns': {'heap_alloc': 3}}, 'patterns.heap_alloc must be an object'),
    ({'patterns': {'heap_alloc': {'flagged': '2', 'confirmed': 1}}}, 'patterns.heap_alloc.flagged'),
])
def test_plan_cli_rejects_malformed_calibration(tmp_path, capsys, calibration, field):
    code, out = _run(tmp_path, capsys, calibration=calibration)
    assert code == 2
    assert 'cal.json' in out.err and field in out.err


def test_invalid_json_names_the_file(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, manifest='{"tasks": [')
    assert code == 2 and 'manifest.json' in out.err and 'not valid JSON' in out.err


def test_well_formed_inputs_still_score(tmp_path, capsys):
    code, out = _run(tmp_path, capsys, calibration={'patterns': {'heap_alloc': {'flagged': 2, 'confirmed': 1}}})
    assert code == 0
    assert json.loads(out.out)['impact']['tasks'][0]['task'] == 'brake'


def test_loaders_accept_in_memory_objects_and_stay_idempotent():
    manifest = load_perf_manifest(GOOD_MANIFEST)
    assert load_perf_manifest(manifest) == manifest
    assert load_profile(None) == {'tasks': {}}
    assert load_profile({'tasks': {'brake': None}})['tasks'] == {'brake': None}
    with pytest.raises(ValueError, match='perf manifest: tasks must be a list'):
        load_perf_manifest({'tasks': 'brake'})
    with pytest.raises(ValueError, match='baseline profile: tasks must be an object'):
        load_profile({'tasks': ['brake']})
