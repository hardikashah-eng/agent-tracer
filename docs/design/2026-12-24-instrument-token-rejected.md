# Auto-instrument runner: report a refused session as refused, not unreachable

Date: 2026-12-24 · Scope: `backend/instrument/__main__.py` (`main`, `_rejected_message`) · Status: proposed

## Problem

`python -m backend.instrument` opens a session with `TelemetryClient.connect()` and turns any
`OSError` into "cannot reach the server at URL (...); start it with `agent-tracer serve` ...".
`urllib.error.HTTPError` is a subclass of `OSError`, so when the server is running and answers
401 (wrong or missing `AGENT_TRACER_INGEST_TOKEN`, or a server started without one) the user is
told to start a server that is already up. The only hint is the `HTTP Error 401: Unauthorized`
buried in the parentheses.

## Change

`main` catches `HTTPError` before `OSError`:

- 401 / 403: "the server at URL rejected the ingest token (HTTP 401); start the server and this
  run with the same AGENT_TRACER_INGEST_TOKEN".
- Any other status: "the server at URL answered HTTP <code> <reason> when opening a session;
  check that --url / AGENT_TRACER_URL points at the agent-tracer server" (a 404 usually means the
  URL points at some other service).
- Connection refused, DNS failure and timeouts keep the existing "cannot reach" message.

The script still does not run when the session is refused, and the exit is still a
`SystemExit` with a message, so exit codes are unchanged.

## Trade-offs and assumptions

- The server answers 401 both for a wrong token and for a server started without one; the
  message covers both by asking for the same token on both sides rather than guessing which.
- The token is never echoed, only its variable name.
- The helper sits after `main` rather than before it so it does not touch the hunk that open
  PR #121 changes around `build_parser` / `main`'s first lines.

## Follow-ups

- `backend/hil/recorder.py` posts with the same token and may deserve the same distinction.
