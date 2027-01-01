# Paired-trial input errors: ValueError in the library, 422 at the API

Date: 2026-12-22 · Status: implemented on `claude/2026-12-22-trials-input-errors`

## Problem
- `backend.trials.summarize` called `p.get(...)` on every entry. A non-object entry such as `[1, 2]`
  raised `AttributeError`, and a non-sequence input (`None`, an int, a dict, a generator) raised
  `TypeError` or `AttributeError`. Callers that catch `ValueError` for bad input got a crash instead.
- `POST /api/trials` validated each pair with Pydantic but then called `summarize` without a
  `try`. Duplicate or empty `trial_id` values pass the `Pair` model, so `summarize` raised
  `ValueError('Trial IDs must be nonempty and unique')` and the route returned a 500.

## Change
- `summarize` accepts only a list or tuple of 2–1000 entries, and each entry must be a dict.
  Anything else raises `ValueError` with the existing or a new plain message.
- `/api/trials` wraps `summarize` and turns `ValueError` into `HTTPException(422, message)`, the
  pattern other routes in `backend/main.py` already use. The check runs before the analysis
  session is created, so a rejected request leaves no empty session behind.

## Alternatives considered
- Validate unique IDs in the Pydantic `TrialRequest` model. Rejected: it duplicates the rule that
  lives in `summarize`, and the two could drift.
- A global `ValueError` exception handler. Rejected: it would also hide genuine server bugs as 422s.

## Limits
- Tuples are accepted alongside lists; other sequences (e.g. a custom `Sequence`) are rejected.
- The API regression test lives in `tests/test_workbench.py`, which needs FastAPI; the new
  `tests/test_trials_input.py` checks the route's `try/except` from source so it runs without it.
