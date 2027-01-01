# Perf gate bootstrap: one unit per interval

Date: 2026-12-22 · Area: `backend/perf/stats.py` (`compare`)

## Problem

`compare` reports the change of a metric's mean as a relative change, or as an absolute
difference when the baseline mean is zero (`absolute: True`). The point estimate used the
full baseline mean to pick the unit, but each bootstrap draw picked its own: a resample whose
baseline mean was zero contributed `candidate - baseline` in metric units, every other draw a
relative change. The 95% interval then mixed fractions with milliseconds (or seconds), and the
verdict depended on the metric's units:

- `compare([0, 0, 100], [0, 0, 100], 0.10)` gave `ci = [-1.0, 66.7]` (read as +6667%).
- `compare([0, 0.02, 0, 0], [0.02] * 4, 0.10)` (candidate mean 2.5x the baseline) gave
  `inconclusive`: draws of 0.02 "absolute seconds" sat below the 10% threshold and dragged the
  lower bound down. Multiplying both samples by 1000 changed the verdict.

A randomized sweep over small zero-heavy samples found the verdict changed in about 4% of cases.

## Decision

The full baseline mean fixes the unit for the whole interval, matching `change` and the
`absolute` flag that `check.py` uses to format the result:

- baseline mean is zero: every draw is an absolute difference (unchanged behaviour);
- otherwise every draw is a relative change, and resamples whose baseline mean is zero are
  skipped (no relative change exists for them). Percentiles are taken over the kept draws;
  if none is kept, the interval collapses to the point estimate.

## Trade-offs

- Skipping zero-baseline resamples conditions the bootstrap on a non-zero resampled baseline.
  With heavily zero-filled baselines this slightly narrows the interval compared with a method
  that models those resamples (they would be +inf relative changes). Alternatives considered:
  treating them as +inf/-inf (makes nearly every such metric inconclusive forever) or switching
  the whole metric to absolute units whenever any sample is zero (changes the meaning of
  `change` and of the threshold for existing metrics).
- Identical samples can still be `inconclusive` when they are very noisy:
  `compare([0, 0, 1], [0, 0, 1], 0.10)` keeps `ci = [-1.0, 1.0]`, because a three-run sample
  with two zero runs genuinely supports a relative change anywhere from -100% to +100%.
  The early-stopping helper then asks for more repetitions, which is the intended behaviour.
