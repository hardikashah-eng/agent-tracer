# Conservative t values for verification verdicts

Date: 2026-12-21. Scope: `backend/advisor/verify.py` (`T95`, `_t95`).

## Problem

`evaluate_plan` marks a recommendation **confirmed** when the 95% t-interval of the paired per-task change
lies entirely below zero. `_t95(df)` looked up the critical value in a sparse table by taking the first
row with `df <= key`, which is the next *larger* df and therefore a *smaller* t value:

| df | used on main | correct (two-sided 95%) |
|----|--------------|-------------------------|
| 11 | 2.18 (row 12) | 2.201 |
| 13 | 2.13 (row 15) | 2.160 |
| 16 | 2.09 (row 20) | 2.120 |
| 31-120 | 1.96 (normal) | 2.040 ... 1.980 |

Every gap made the interval too narrow, so a borderline result could read as confirmed. Plans size
trials at 5-200 pairs, so df 31 and up is a normal case, not an edge case.

## Change

- `T95` now holds every df from 1 to 30, then rows 40, 50, 60, 80, 100 and 120, at 3 decimals, from the
  NIST/SEMATECH e-Handbook, section 1.3.6.7.2. The values were also checked by numerically integrating the
  Student's t density.
- `_t95` returns the row for the largest listed df that is `<= df`. Since t falls as df grows, that value is
  never below the exact one. Above 120 it stays at 1.980 rather than dropping to 1.96.

## Trade-offs

- Between listed rows above 30 the interval is slightly wider than exact (worst case df 39: 2.042 vs 2.023,
  about 1%). This only moves borderline cases towards "inconclusive", never towards "confirmed".
- No SciPy dependency; an exact quantile function would remove the gap but adds a heavy dependency for
  one number.
- Rounding to 3 decimals can sit up to 0.0005 below the exact value; this is far below the effects
  the verdict is meant to judge.

## Tests

`tests/test_verify_t_interval.py` (no FastAPI import): table values and monotonicity, plus two
`evaluate_plan` cases that read "confirmed" on main and "inconclusive" now (df 11 with t statistic 2.19,
df 31 with t statistic 2.0), and one clear effect that stays confirmed.
