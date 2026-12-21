"""Context ablation must treat numeric and string message ids the same way."""
import pytest

from backend.causal import experiment


def _snap(ids):
    a, b, c = ids
    return {'seq': 5, 'payload': {'messages': [
        {'id': a, 'role': 'system', 'content': 'You are a coding agent.'},
        {'id': b, 'role': 'tool', 'content': 'traceback: timeout after 30s'},
        {'id': c, 'role': 'user', 'content': 'fix it'},
    ]}}


def test_numeric_snapshot_ids_with_string_request_remove_the_message():
    numeric = experiment(_snap((1, 2, 3)), ['2'], 30, 7)
    strings = experiment(_snap(('1', '2', '3')), ['2'], 30, 7)
    # Removing the traceback flips the surrogate's action; before the fix the
    # numeric-id snapshot kept the message and reported no change at all.
    assert numeric['variant_actions'] == strings['variant_actions']
    assert numeric['variant_actions']['fix_timeout'] == 0
    assert numeric['delta'] == strings['delta'] > 0


def test_system_guard_applies_to_numeric_ids():
    with pytest.raises(ValueError, match='system/developer'):
        experiment(_snap((1, 2, 3)), ['1'])


def test_numeric_remove_ids_match_string_snapshot_ids():
    res = experiment(_snap(('1', '2', '3')), [2], 30, 7)
    assert res['variant_actions']['fix_timeout'] == 0
    assert res['removed_ids'] == ['2']
    with pytest.raises(ValueError, match='system/developer'):
        experiment(_snap(('1', '2', '3')), [1])


def test_unknown_ids_still_rejected():
    with pytest.raises(ValueError, match='Unknown message IDs'):
        experiment(_snap((1, 2, 3)), ['9'])
