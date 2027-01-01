# Span label delete and save errors

Date: 2026-12-23 · Status: proposed

## Problem
`SpanLabels.jsx` deleted a label with a bare `fetch(..., {method:'DELETE'})` and reloaded
without checking `r.ok` and without a try/catch. A 404 (label already gone), a 5xx or an
auth failure looked exactly like a successful delete, and a network failure became an
unhandled promise rejection with no message. Saving had the same network gap, and a 422
whose `detail` is FastAPI's list of `{loc, msg}` objects was passed straight to `setError`,
so React was asked to render an array of objects.

## Decision
Move the request handling into a plain module, `frontend/src/labelRequests.js`, so
`node --test` can cover it without JSX or node_modules:

- `saveLabel(base, body, fetchFn)` and `removeLabel(base, id, fetchFn)` return `{ok: true}` or
  `{error}`; they never throw.
- `errorText(detail, fallback)` turns a string or a 422 list into one line of text.
- The component shows `error` and, on a failed delete, leaves the list untouched; it reloads
  only after a confirmed delete or save, and clears any old error on success.

## Trade-offs
- On a 404 the label is in fact gone, but the list keeps showing it until the next load, with
  "Label not found" beside it. Reloading on failure would also overwrite the error with the
  load error when the network is down; keeping the list as is was the simpler, predictable rule.
- The component test is a source check (regex on `SpanLabels.jsx`), because the frontend has no
  JSX test runner; it guards the wiring, not the rendering.
- `load()` still turns a non-OK list response into an empty list; left as a follow-up.

## Not changed
Backend endpoints, `labels.js` (touched by an open PR), and the Advisor panel.
