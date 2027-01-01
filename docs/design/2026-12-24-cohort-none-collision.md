# Infrastructure cohorts: missing metadata no longer joins the "None" cohort

## Problem

`backend.infrastructure.correlate` (behind `GET /api/infrastructure` and the
**Infrastructure cohorts** button) builds the list of cohort values only from runs
that carry a field, then fills each cohort with
`str(s.metadata.get(field)) == value`. For a run without the field, or with it set
to null, that expression is `str(None) == 'None'`. So as soon as one run reports the
text `None` for a field (a harness that wrote `str(bsp)` for an unset BSP, say), every
completed or failed run that lacks the field joins that cohort.

Reproduction on `main`: run A has `bsp_version: "None"` and completed; run B has no
`bsp_version` and failed; run C has `bsp_version: null` and failed. The report shows a
`bsp_version = None` cohort with 3 runs, 2 failed (67 %), and B's and C's
`infra.metrics` timings in its mean and p95. The true cohort is A alone, 0 % failed.
The docs say missing metadata is reported, not grouped.

## Change

Cohort membership now requires the field to be present and non-null, matching the
rule that already builds the value list. One line in `correlate`; the output schema is
unchanged.

## Trade-offs and assumptions

- Values still group by their text, so `7` and `"7"` remain one cohort, as before. That
  keeps a harness that sends node IDs as numbers on some runs and strings on others in
  one cohort; splitting by type would be a separate change.
- `False` and `0` are present values and still form cohorts.
- `matched_dimensions` and `missing_metadata_runs` are untouched here; an open PR
  already changes how they treat null.

## Tests

`tests/test_infrastructure_cohorts.py`: three pure tests (no FastAPI) on `correlate`,
one of which fails on `main`, and one `/api/infrastructure` route test that skips
without FastAPI and runs in CI.
