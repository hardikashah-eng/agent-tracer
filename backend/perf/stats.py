"""Statistics for HIL comparisons: candidate vs main on the same rig, repeated runs, confidence intervals.

A single run against a single run is noise. Each metric is compared with a
seeded bootstrap confidence interval of the relative change of the mean:

  regressed     the whole interval is worse than the threshold
  ok            the whole interval is within the threshold
  inconclusive  the interval straddles the threshold: run more repetitions

``next_step`` supports early stopping: stop as soon as the decision is clear.
"""
from __future__ import annotations

import math
import random
from statistics import fmean


def _worse(base: float, cand: float, higher_is_better: bool) -> float:
    if base == 0:
        return (base - cand) if higher_is_better else (cand - base)  # absolute when the baseline is zero
    change = (cand - base) / abs(base)
    return -change if higher_is_better else change


def compare(baseline: list, candidate: list, threshold: float, *, higher_is_better: bool = False,
            iterations: int = 2000, seed: int = 7, confidence: float = 0.95) -> dict:
    baseline = [float(x) for x in baseline or []]
    candidate = [float(x) for x in candidate or []]
    if not baseline or not candidate:
        return {'decision': 'no_baseline' if candidate else 'no_data', 'n_baseline': len(baseline),
                'n_candidate': len(candidate), 'baseline_mean': fmean(baseline) if baseline else None,
                'candidate_mean': fmean(candidate) if candidate else None, 'change': None, 'ci': None,
                'threshold': threshold}
    base_mean, cand_mean = fmean(baseline), fmean(candidate)
    point = _worse(base_mean, cand_mean, higher_is_better)
    if len(baseline) < 2 or len(candidate) < 2:
        lo = hi = point
    else:
        rng = random.Random(seed)
        draws = []
        for _ in range(iterations):
            b = fmean(rng.choice(baseline) for _ in baseline)
            c = fmean(rng.choice(candidate) for _ in candidate)
            draws.append(_worse(b, c, higher_is_better))
        draws.sort()
        tail = (1 - confidence) / 2
        lo, hi = draws[int(tail * (iterations - 1))], draws[int((1 - tail) * (iterations - 1))]
    if len(baseline) < 2 or len(candidate) < 2:
        decision = 'inconclusive'
    elif lo > threshold:
        decision = 'regressed'
    elif hi <= threshold:
        decision = 'ok'
    else:
        decision = 'inconclusive'
    return {'decision': decision, 'n_baseline': len(baseline), 'n_candidate': len(candidate),
            'baseline_mean': base_mean, 'candidate_mean': cand_mean, 'change': point, 'ci': [lo, hi],
            'threshold': threshold, 'absolute': base_mean == 0}


def next_step(baseline: list, candidate: list, threshold: float, max_repetitions: int, **kw) -> str:
    """Early stopping for HIL repetitions: 'stop_ok', 'stop_regressed', 'continue' or 'stop_inconclusive'."""
    result = compare(baseline, candidate, threshold, **kw)
    if result['decision'] == 'ok':
        return 'stop_ok'
    if result['decision'] == 'regressed':
        return 'stop_regressed'
    return 'stop_inconclusive' if len(candidate or []) >= max_repetitions else 'continue'


def budget_value(metric: str, samples: list, *, higher_is_better: bool = False) -> float | None:
    """Value checked against an absolute budget: worst run for peaks, misses and stack; mean otherwise.

    The worst run is the highest sample for a lower-is-better metric and the lowest for a
    higher-is-better one (a ``peak_fps`` floor is broken by the slowest run, not the fastest).
    """
    if not samples:
        return None
    worst_case = metric.startswith(('peak', 'max')) or metric.endswith('misses') or 'stack' in metric
    if not worst_case:
        return fmean(samples)
    return min(samples) if higher_is_better else max(samples)


def mover_delta(entry: dict) -> float | None:
    """A profile-diff entry's ``delta_pct`` as a finite number, or None when the runner sent none or a non-number."""
    value = entry.get('delta_pct')
    if isinstance(value, bool):
        return None
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def format_mover_delta(entry: dict) -> str:
    """``+1.2%`` for a profile-diff entry, or ``n/a`` when its delta is missing or not a number."""
    value = mover_delta(entry)
    return 'n/a' if value is None else f'{value:+.1f}%'
