# Overview search: stop matching "None" for missing fields

Date: 2026-12-22 · Status: proposed · Area: `backend/overview.py`

## Problem

The session overview query (`GET /api/overview?q=`, `python -m backend.overview -q`) builds
one search string per row from the id, goal, metadata, models, top tools and first error
message. Each part went through `str()`, so a missing goal or a run with no errors added
the literal text `None`. Searching `none`, `one` or `non` therefore matched nearly every
session: any run without a goal, and every run that had no errors.

## Change

`_matches` skips parts that are `None` before joining them. Present values are searched as
before; real text that contains "none" or "one" (a goal such as "fix the phone parser")
still matches.

## Decisions

- **One-line fix on the last line of the expression.** Open PR #94 rewrites the first line
  of the same expression (metadata text); changing only the final line keeps an unchanged
  line between the two edits, so both merge without conflict and the filter also applies
  to #94's version.
- Only `None` is dropped. Empty strings and `{}` (empty metadata JSON) are left as they
  were; they cannot produce a false match for a non-trivial query.

## Limits and follow-ups

- `top_tools` keys still pass through `map(str, ...)`, so a tool event with no name would
  add `None`. No importer or SDK emits a nameless tool call today.
- Parts are still joined with spaces, so a query can span two fields (for example the end
  of the id and the start of the goal). Unchanged here.

## Tests

`tests/test_overview_search_none.py` (no FastAPI import): a goal-less, error-free run no
longer matches `none`/`None`/`one`/`non`; real goal, tool, model, id and error text still
match. Five of its six tests fail on `main`.
