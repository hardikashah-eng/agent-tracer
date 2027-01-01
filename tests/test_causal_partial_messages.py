"""Externally posted context.snapshot events may omit message `id` or `role`.

POST /api/external/sessions/{sid}/events stores the payload as posted, so the
provenance graph and the ablation demo must not raise KeyError (HTTP 500) on it.
"""
import copy

import pytest

from backend.causal import experiment, provenance


def snap(seq, messages, name='model-a'):
    return {'seq': seq, 'kind': 'context.snapshot', 'name': name, 'payload': {'messages': messages}}


def test_provenance_fills_missing_id_and_role_like_snapshot_context():
    ev = snap(1, [{'role': 'user', 'content': 'hi'}, {'id': 'tool-1', 'content': 'out'}, {'content': 'bare'}])
    graph = provenance([ev])
    by_id = {item['id']: item for item in graph['items']}
    assert set(by_id) == {'user-0', 'tool-1', 'unknown-2'}
    assert by_id['tool-1']['role'] == 'unknown'
    assert len(graph['edges']) == 3


def test_provenance_tracks_index_ids_across_snapshots():
    graph = provenance([snap(1, [{'role': 'user', 'content': 'hi'}]), snap(2, [{'role': 'user', 'content': 'hi'}], 'model-b')])
    assert len(graph['items']) == 1
    assert [s['seq'] for s in graph['items'][0]['seen_in']] == [1, 2]


def test_provenance_skips_non_object_messages_and_missing_list():
    graph = provenance([snap(1, ['plain string', {'id': 'a', 'role': 'user', 'content': 'x'}]),
                        {'seq': 2, 'kind': 'context.snapshot', 'name': 'm', 'payload': {}}])
    assert [i['id'] for i in graph['items']] == ['a']
    assert len(graph['models']) == 2


def test_experiment_accepts_messages_without_id_or_role():
    ev = snap(3, [{'role': 'tool', 'content': 'traceback timeout'}, {'id': 'b', 'content': 'fix it'}])
    before = copy.deepcopy(ev)
    result = experiment(ev, ['tool-0'], 30, 7)
    assert result['delta'] > 0
    assert result['variant_actions']['fix_timeout'] == 0
    assert experiment(ev, ['b'], 5, 7)['removed_ids'] == ['b']
    assert ev == before  # stored event is not mutated


def test_experiment_still_guards_system_messages_without_id():
    ev = snap(3, [{'role': 'system', 'content': 'rules'}, {'role': 'user', 'content': 'hi'}])
    with pytest.raises(ValueError, match='system/developer'):
        experiment(ev, ['system-0'])
    with pytest.raises(ValueError, match='Unknown message IDs'):
        experiment(ev, ['missing'])


def test_experiment_on_snapshot_without_messages_is_a_value_error():
    with pytest.raises(ValueError, match='Unknown message IDs'):
        experiment({'seq': 4, 'kind': 'context.snapshot', 'name': 'm', 'payload': {}}, ['x'])


def test_experiment_numeric_ids_match_string_remove_ids():
    ev = snap(5, [{'id': 1, 'role': 'system', 'content': 's'}, {'id': 2, 'role': 'tool', 'content': 'timeout traceback'}])
    with pytest.raises(ValueError, match='system/developer'):
        experiment(ev, ['1'])
    assert experiment(ev, ['2'], 10, 7)['variant_actions']['fix_timeout'] == 0
