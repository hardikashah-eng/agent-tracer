# A repeated session ID counts once in multi-session reports

## Problem

`GET /api/usage`, `GET /api/advisor` and `GET /api/advisor/verification` take a repeatable
`session_id` query parameter. Each ID was looked up and passed on as given, so
`?session_id=a&session_id=a` handed the same run to the report twice:

- usage: input/output tokens and inferred cost doubled, and `sessions` listed `a` twice;
- advisor: `summary.sessions` was 2, every token and call total doubled, and a tool used in the
  only selected run showed `session_share: 0.5` (one distinct session out of a count of two).
  The doubled totals then feed recommendation savings and verification-plan baselines.

The CLI already does the right thing: `python -m backend.usage --session a --session a` builds
`set(args.session)`. A repeated ID shows up easily when a script builds the query from labels,
outcomes or a list of failing runs, where one run appears more than once.

## Change

`backend/session_select.py` adds `select_sessions(ids, lookup, everything)`: the named sessions,
each once, in first-mention order (`dict.fromkeys`), or every non-analysis session when no IDs
are given. `backend/main.py`'s `_chosen_sessions` calls it, and `/api/usage` now uses
`_chosen_sessions` instead of its own copy of the same selection. An unknown ID still returns 404.

The helper sits in its own module, outside `main.py`, so its tests run without FastAPI.

## Trade-offs

- IDs are compared as given. Two different strings never name the same session in the tracer,
  so there is no need to compare after lookup.
- First-mention order keeps the order the caller asked for, which the advisor's `sessions` rows
  and the usage `sessions` rows follow.

## Tests

`tests/test_session_select.py`: helper behaviour and the usage/advisor totals without FastAPI;
two API tests (`/api/usage`, `/api/advisor`, `/api/advisor/verification`) that skip when
FastAPI is missing and run in CI.
