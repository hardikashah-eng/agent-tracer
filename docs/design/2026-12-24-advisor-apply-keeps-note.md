# Advisor "Mark applied": keep the note and show a readable error when recording fails

Date: 2026-12-24 · Area: `frontend/src/AdvisorPanel.jsx`, new `frontend/src/ledgerApply.js`

## Problem

Each recommendation in the Harness Advisor panel has a "What changed?" note box and a
**Mark applied** button. The button ran `onApply(...).then(() => setNote(''))`. `apply` in
`AdvisorPanel` caught every error itself (to show it) and so always resolved. The note was
therefore cleared even when `POST /api/advisor/ledger` failed, and the user had to retype it.

Failures that reach this path:

- 404 when the recommendation is not in the all-sessions report the endpoint rebuilds (for example
  one found with the "This run" scope only).
- 422 for a note over 2000 characters (`LedgerRequest.note`), or any other validation error.
- 500 or a network error.

For a 422, FastAPI's `detail` is a list of objects, and `Error(list)` rendered as
`[object Object]`, so the user lost the note and got no reason.

## Change

- `ledgerApply.js` holds the request: `recordApplied` posts the same body as before and rejects
  with a readable message (`applyFailureMessage`: a string `detail`, else `field: msg` for each
  validation error, else `Could not record (<status>)`).
- `applyRecommendation` resolves `true` after a stored entry and a refresh, and `false` after
  calling `onError` when recording failed; nothing is refreshed then.
- `AdvisorPanel.apply` returns that boolean; the button clears the note only on `true`.
- The logic sits in a plain `.js` module because `node --test` cannot import JSX without a build.

## Trade-offs and assumptions

- The import of `ledgerApply.js` is the first line of `AdvisorPanel.jsx`, ahead of React, so it
  does not touch lines that open PRs #142 and #144 edit. Import order has no effect here.
- `#144` adds `ledgerRemove.js` with its own `failureMessage`; this change does not depend on that
  unmerged file. Once both land the two helpers can be merged into one module.
- On a successful POST the behaviour is unchanged: re-analysis runs, then the note clears.
- The source-wiring test reads `AdvisorPanel.jsx` as text, because the component cannot be rendered
  under `node --test`; it pins the one call site this fix is about.

## Not changed

- The note box has no `maxLength`; a note over 2000 characters still reaches the server, which
  now explains the 422. Adding `maxLength={2000}` is a possible follow-up.
- The 404 body comes from `str(KeyError(...))` in `backend/main.py`, so it carries extra quotes.
- `busy` stays set during the refresh after a successful POST, as before.
