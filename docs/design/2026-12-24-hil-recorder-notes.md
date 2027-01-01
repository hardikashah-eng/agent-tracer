# HIL recorder: one note per failure cause, naming the variable to fix

Date: 2026-12-24 · Scope: `backend/hil/recorder.py` (`Recorder`) · Status: proposed

## Problem

`Recorder.emit` appended a note for every event that failed to reach agent-tracer.
`hil run --background` emits `hil.plan` and `build.completed` through one recorder,
so with the tracer down the result (and the `summary` an agent reads) carried the
same line twice:

```
Note: agent-tracer recording failed (connection refused); event kept in .hil/events.jsonl
Note: agent-tracer recording failed (connection refused); event kept in .hil/events.jsonl
```

The note also never said which events were lost, and an HTTP refusal read as
`HTTP Error 401: Unauthorized` or `HTTP Error 404: Not Found`, without saying that
the fix is the ingest token variable or the session variable (both of which can be
renamed through `tracer.token_env` / `tracer.session_env` in `.hil.json`).

## Change

- The recorder keeps failures grouped by cause; `warnings` (still a list of strings
  read by `core._outcome`) renders one note per distinct cause, listing the event
  kinds that cause lost, e.g. `agent-tracer recording failed for hil.plan,
  build.completed (connection refused); events kept in .hil/events.jsonl`.
- HTTP 401/403 names the configured token variable; 404/409 names the configured
  session variable and the session id. Token values are never included.
- Every event is still attempted (no circuit breaker) and still written to
  `.hil/events.jsonl` first.

## Trade-offs and assumptions

- Still posting after a failure keeps a transient blip from losing later events
  (a build between `hil.plan` and `build.completed` can take an hour), at the cost of
  up to one 5 s timeout per event when the host is unreachable.
- The session id is shown in the 404/409 note; it is an identifier, not a secret.
- `warnings` changed from a mutable list attribute to a read-only property; nothing
  in the repo appended to it from outside the class.

## Not changed / follow-ups

- A synchronous `hil run` builds a new recorder in `wait()`, so failures of
  `hil.plan`/`build.completed` from the first recorder still do not reach the final
  notes (the `hil.result` failure does). Fixing that touches `hil/core.py`, which open
  PRs are editing.
- A `.hil.json` `tracer` section with the token or session variable unset records
  nothing remotely and says nothing. A note there would show on every run for anyone
  who copied the example config, so it is left for a separate decision.
