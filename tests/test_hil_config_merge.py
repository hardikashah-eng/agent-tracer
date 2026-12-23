"""`.hil.json` sections merge over dict-valued defaults instead of replacing them."""
import json

import pytest

from backend.hil import core
from backend.hil.config import DEFAULTS, HilError, State, load_project
from tests.test_hil import change, write_config
from tests.test_hil import repo  # noqa: F401  (pytest fixture)


def _write(tmp_path, cfg):
    (tmp_path / '.hil.json').write_text(json.dumps(cfg))
    return load_project(tmp_path, env={})


def test_empty_budget_keeps_default_job_cap(tmp_path):
    p = _write(tmp_path, {'perf_manifest': 'm.json', 'budget': {}})
    assert p.config['budget']['jobs_per_session'] == DEFAULTS['budget']['jobs_per_session'] == 4


def test_partial_budget_keeps_cap_and_extra_keys(tmp_path):
    p = _write(tmp_path, {'perf_manifest': 'm.json', 'budget': {'note': 'shared rig'}})
    assert p.config['budget'] == {'jobs_per_session': 4, 'note': 'shared rig'}


def test_explicit_values_still_win(tmp_path):
    p = _write(tmp_path, {'perf_manifest': 'm.json', 'budget': {'jobs_per_session': None},
                          'runner': {'type': 'http', 'url': 'https://farm.invalid'}, 'retries': 0})
    assert p.config['budget'] == {'jobs_per_session': None}
    assert p.config['runner'] == {'type': 'http', 'url': 'https://farm.invalid'}
    assert p.config['retries'] == 0


def test_partial_runner_keeps_default_type(tmp_path):
    p = _write(tmp_path, {'perf_manifest': 'm.json', 'runner': {'polls_until_done': 1}})
    assert p.config['runner'] == {'type': 'mock', 'polls_until_done': 1}


def test_loaded_config_does_not_share_defaults(tmp_path):
    p = _write(tmp_path, {'perf_manifest': 'm.json'})
    p.config['budget']['jobs_per_session'] = 99
    p.config['runner']['type'] = 'http'
    assert DEFAULTS['budget'] == {'jobs_per_session': 4}
    assert DEFAULTS['runner'] == {'type': 'mock'}
    assert load_project(tmp_path, env={}).config['budget']['jobs_per_session'] == 4


def test_non_dict_user_value_replaces_default(tmp_path):
    p = _write(tmp_path, {'perf_manifest': 'm.json', 'budget': None})
    assert p.config['budget'] is None


def test_non_object_config_is_a_user_error(tmp_path):
    (tmp_path / '.hil.json').write_text('[1, 2]')
    with pytest.raises(HilError) as exc:
        load_project(tmp_path, env={})
    assert exc.value.code == 2


def test_run_enforces_default_cap_with_empty_budget(repo):  # noqa: F811
    write_config(repo, budget={})
    project = load_project(repo, env={})
    state = State(project)
    data = state.load()
    data['jobs_used'] = 4
    state.save(data)
    change(repo, 'v.push_back(out);')
    with pytest.raises(HilError) as exc:
        core.run(project)
    assert exc.value.code == 3 and '4/4' in str(exc.value)
