# Diagnosis panel shows the server's error detail

## Problem

`DiagnosisPanel.jsx` threw `Diagnosis failed (${status})` for any non-2xx
response and never read the body. The backend's `HTTPException` responses
carry the reason in `{"detail": ...}` (for example `Session not found` on a
404), so the panel told the user only a number.

## Change

A small pure module, `frontend/src/diagnosisError.js`, builds the message:

- `detail` is a non-empty string: `Diagnosis failed (404): Session not found`.
- `detail` is a FastAPI validation list: each item becomes `field: msg`, with
  the leading location (`body`, `query`, `path`, `header`, `cookie`) dropped,
  joined with `; `.
- Anything else (plain text, HTML from a proxy, empty or non-object JSON, an
  unreadable body): the status line alone, as before.
- Detail longer than 300 characters is clipped with `…`.

The panel calls `readDiagnosisError(response)` in place of the fixed string.
The module is local to the Diagnosis panel and shares no code with other
panels' error helpers, to stay clear of open PRs that touch those files.

## Trade-offs

- The body is read as text and parsed with `JSON.parse`, rather than
  `response.json()`, so a non-JSON body never throws inside the error path.
- Non-JSON bodies are not echoed, so a proxy's HTML page never lands in the
  panel; the user then sees only the status, as today.
- The server's `detail` is shown verbatim (after trimming and clipping). It
  is rendered as React text, so it cannot inject markup.

## Tests

`frontend/src/diagnosisError.test.js` (node, no FastAPI needed) covers string
and list detail, fallbacks, an unreadable body, clipping, and that the panel
uses the helper. The suite fails on main.
