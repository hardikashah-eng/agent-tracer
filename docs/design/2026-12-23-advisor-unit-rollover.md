# Advisor panel: number and duration formatting at unit boundaries

Date: 2026-12-23
Scope: `frontend/src/advisorView.js` (`fmt`, `fmtMs`) and its test.

## Problem

The Harness Advisor panel picks a unit before rounding. A value just under a
boundary therefore rounds up to a number the next unit should show:

| Input | Before | After |
|---|---|---|
| `fmtMs(999.6)` | `1000 ms` | `1.0 s` |
| `fmtMs(9960)` | `10.0 s` | `10 s` |
| `fmtMs(-1500)` | `-1500 ms` | `-1.5 s` |
| `fmt(999600)` | `1000k` | `1.0M` |
| `ticks(4999, 5)` labels | `0 ms, 1000 ms, 2.0 s, …` | `0 ms, 1.0 s, 2.0 s, …` |

The axis case is the one people see most: any waterfall whose span is just
under a multiple of 5 s puts a "1000 ms" tick next to "2.0 s". The same helpers
label the latency bar, waterfall rows and tooltips, the tool scorecard and the
token/savings cards.

## Change

Decide the unit from the rounded value:

- `fmtMs`: round to whole ms first; under 1000 stays in ms. Otherwise format
  seconds to one decimal, and drop the decimal when that rounded value reaches
  10 s. Uses the magnitude, so negative values follow the same rule.
- `fmt`: compute the rounded thousands; if that reaches 1000, show millions.

Behaviour away from the boundaries is unchanged (existing tests pass as is).

## Trade-offs and assumptions

- `toFixed` works on binary floats, so 9,950 ms shows as `9.9 s` (9.95 is
  stored as 9.9499…). That matches what `toFixed` already did and is not a
  boundary rollover.
- Negative durations are not produced by today's backend (overhead is clamped),
  so the sign handling is for consistency, not a reported case.
- `fmt` values in 9,999.5–9,999.99 still render `10,000` via `toLocaleString`
  while 10,000 renders `10k`; both are correct numbers, so this is left alone.
