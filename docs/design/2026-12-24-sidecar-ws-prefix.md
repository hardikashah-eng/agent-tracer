# Sidecar WebSocket keeps the `?api=` path prefix

## Problem

The sidecar reads an optional `?api=` base. HTTP requests use `API + '/api/...'`,
so a base of `https://host/tracer` calls `https://host/tracer/api/sessions`. The
live stream built its URL with `new URL(API)` and then overwrote the pathname
with `/ws/sessions/ID`, so it went to `wss://host/ws/sessions/ID` and dropped
`/tracer`. Behind a reverse proxy at a sub-path the session list loaded but the
panel stayed "Offline" and never received live events. A relative base such as
`?api=/tracer`, which works for `fetch`, made `new URL(API)` throw inside the
effect, so no socket was opened at all.

## Change

- `frontend/src/sidecarUrls.js` holds a pure `sessionSocketUrl(api, sid, pageHref)`:
  resolve the base against the page address, switch to `ws:`/`wss:`, append
  `/ws/sessions/<encoded id>` to the base path (trailing slashes trimmed), and
  drop any query or fragment from the base.
- `sidecar.jsx` imports it and calls it in place of the inline URL code (one
  import line, one changed line).
- `frontend/src/sidecarUrls.test.js` covers origin-only, prefixed, trailing-slash,
  relative and encoded cases. Three of its four tests fail against the old logic.

## Trade-offs and assumptions

- Assumes the proxy forwards `<prefix>/ws/...` to the backend's `/ws/...`, the
  same way it must already forward `<prefix>/api/...` for HTTP to work.
- A query string or fragment on the base is dropped for the socket. The old
  code kept it; the HTTP path concatenation never handled one sensibly anyway.
- The default (`location.origin`) produces the same URL as before.

## Not changed

- HTTP requests still use plain concatenation, so `?api=http://h/` (trailing
  slash) gives `//api/...`; most servers accept it, and changing `request` would
  touch a line other work may edit.
- The main debugger (`main.jsx`) always uses root-relative `/api` and
  `/ws` paths; it has no `?api=` option, so serving it under a sub-path is out of
  scope here.
