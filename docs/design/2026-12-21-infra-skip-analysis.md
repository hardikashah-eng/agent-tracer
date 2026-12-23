# Infrastructure cohorts skip analysis sessions

## Problem
`POST /api/trials` and `POST /api/sessions/{sid}/intervention` record their results as new
sessions with `metadata.analysis` set and status `completed`. `GET /api/infrastructure` passed
every session to `correlate`, so each such result counted as a completed run: `included_runs`
went up by one, and because analysis sessions carry none of the cohort fields
(`node_id`, `binary_version`, `bsp_version`, `scenario_id`, `model_version`),
`missing_metadata_runs` went up too. Usage, advisor and overview already skip these sessions.

## Change
`backend/infrastructure.py` gains `is_analysis(session)`; `correlate` drops analysis sessions
before counting. The filter lives in `correlate`, not in the route in `backend/main.py`, so
every caller gets the same counts and the route needs no edit.

## Trade-offs and assumptions
- Analysis sessions are dropped silently, as in usage and advisor; the report does not gain a
  count of them. `excluded_runs` still means recorded runs that had not finished.
- Any truthy `metadata.analysis` value marks an analysis session, matching the existing filters.
- Cohort groups never included analysis sessions (they lack the cohort fields), so group rates
  are unchanged; only the two totals change.

## Follow-ups
- The `analysis` filter is now written in three places (`main.py` twice, here); a shared helper
  could replace the `main.py` copies once open PRs that edit `main.py` land.
