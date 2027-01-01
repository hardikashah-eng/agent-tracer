# Advisor savings ledger: report a failed removal

Date: 2026-12-23 · Area: `frontend/src/AdvisorPanel.jsx`, new `frontend/src/ledgerRemove.js`

## Problem

The × button on a savings-ledger row called `DELETE /api/advisor/ledger/{id}` and then re-ran the
analysis without looking at the response. `fetch` only rejects on network errors, so a 404 or 500
was treated as success: no error was shown, and the re-analysis replaced the report. On a 500 the row
came back with no explanation; the click looked like it had done nothing.

## Change

- `ledgerRemove.js` holds the request: `deleteLedgerEntry` checks `response.ok` and rejects with the
  API's string `detail` (or `Could not remove ledger entry (<status>)`); `removeLedgerEntry` refreshes
  only after a successful delete and otherwise calls `onError` and leaves the report untouched.
- `AdvisorPanel` uses `removeLedgerEntry(id, {api, refresh: analyze, onError: setError})`.
- The logic lives in a plain `.js` module because `node --test` cannot import JSX without a build.

## Decisions and trade-offs

- A 404 is reported, not treated as "already gone": the row stays until the user re-analyzes. This
  surfaces a stale view (another tab or process removed the entry) instead of hiding it. Alternative:
  refresh on 404 silently; rejected because it hides a disagreement between UI and store.
- No refresh after a failure, so the row stays exactly as the user saw it with the error above.
- FastAPI validation errors (`detail` is a list) fall back to the status message rather than printing
  `[object Object]`.

## Not changed

- `SpanLabels.jsx` `remove` has the same unchecked DELETE (and no `catch`); left for a separate change.
- `AdvisorPanel` does not set `busy` during a delete; double clicks can still send two requests.
