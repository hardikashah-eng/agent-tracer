"""summarize() rejects malformed paired-trial input with ValueError, never AttributeError/TypeError."""
import ast
import pathlib

import pytest

from backend.trials import summarize


def ok(i, baseline=False, variant=True):
    return {'trial_id': str(i), 'baseline': baseline, 'variant': variant}


@pytest.mark.parametrize('pairs', [
    [1, 2],
    [ok(0), 'trial-1'],
    [ok(0), None],
    [ok(0), [('trial_id', '1'), ('baseline', False), ('variant', True)]],
])
def test_non_object_trial_entries_raise_value_error(pairs):
    with pytest.raises(ValueError, match='object'):
        summarize(pairs)


@pytest.mark.parametrize('pairs', [None, 7, {'a': ok(0), 'b': ok(1)}, (ok(i) for i in range(2))])
def test_non_sequence_input_raises_value_error(pairs):
    with pytest.raises(ValueError, match='2–1000'):
        summarize(pairs)


def test_valid_pairs_still_summarize():
    report = summarize([ok(0), ok(1, True, True)])
    assert report['trials'] == 2 and report['paired_delta'] == 0.5
    assert summarize((ok(0), ok(1)))['paired_delta'] == 1


def test_trials_route_turns_summarize_value_error_into_422():
    # Duplicate or empty trial IDs pass the Pair model but make summarize() raise ValueError;
    # the route must map that to a 422 instead of a 500. Checked from source: FastAPI is optional here.
    tree = ast.parse(pathlib.Path(__file__).resolve().parents[1].joinpath('backend', 'main.py').read_text())
    route = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef) and n.name == 'trials')
    guarded = [t for t in ast.walk(route) if isinstance(t, ast.Try)
               and any(isinstance(c, ast.Call) and getattr(c.func, 'id', None) == 'summarize' for b in t.body for c in ast.walk(b))]
    assert guarded, 'summarize() in /api/trials is not wrapped in try/except'
    handler = guarded[0].handlers[0]
    assert getattr(handler.type, 'id', None) == 'ValueError'
    assert '422' in ast.unparse(handler)
