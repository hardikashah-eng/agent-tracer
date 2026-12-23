"""The bootstrap interval in ``backend.perf.stats.compare`` uses one unit for every draw.

When the full baseline mean is not zero the change is relative, so resamples whose baseline
mean happens to be zero must not contribute absolute differences (metric units) to the same
interval. When the full baseline mean is zero every draw is an absolute difference.
"""
import pytest

from backend.perf.stats import compare


def test_identical_samples_with_zero_runs_stay_in_relative_units():
    result = compare([0, 0, 100], [0, 0, 100], 0.10)
    assert not result['absolute']
    lo, hi = result['ci']
    assert lo <= 0 <= hi
    # A relative change can be at most +200% here (baseline mean >= 100/3, candidate mean <= 100);
    # mixing in absolute draws used to push the upper bound to 66.7 (+6667%).
    assert hi <= 2.0


@pytest.mark.parametrize('scale', [0.001, 1, 1000])
def test_relative_interval_and_verdict_do_not_depend_on_units(scale):
    baseline = [0, 0.02, 0.02, 0]
    candidate = [0.03, 0.02, 0.02, 0.03]
    reference = compare(baseline, candidate, 0.10)
    scaled = compare([x * scale for x in baseline], [x * scale for x in candidate], 0.10)
    assert scaled['decision'] == reference['decision'] == 'regressed'
    assert scaled['ci'] == pytest.approx(reference['ci'])


def test_tiny_unit_regression_is_not_masked_by_absolute_draws():
    # Seconds-scale metric: candidate mean is 2.5x the baseline mean.
    result = compare([0.0, 0.02, 0.0, 0.0], [0.02, 0.02, 0.02, 0.02], 0.10)
    assert result['decision'] == 'regressed'
    assert result['ci'][0] > 0.10


def test_zero_baseline_mean_still_uses_absolute_differences_for_every_draw():
    result = compare([0, 0, 0], [1, 1, 1], 0.10)
    assert result['absolute'] and result['decision'] == 'regressed'
    assert result['ci'] == [1.0, 1.0]
    same = compare([0, 0, 0], [0, 0, 0], 0.10)
    assert same['decision'] == 'ok' and same['ci'] == [0.0, 0.0]


def test_all_draws_with_zero_resampled_baseline_fall_back_to_the_point_estimate():
    # seed 1 with one iteration resamples the baseline [0, 4] as [0, 0]: no relative draw exists.
    result = compare([0, 4], [4, 4], 0.10, iterations=1, seed=1)
    assert result['ci'] == [result['change'], result['change']] == [1.0, 1.0]
    assert result['decision'] == 'regressed'
