# Refuse debugger commands on telemetry-only sessions

## Problem

`POST /api/sessions/{id}/command` answered 200 for pause, step, resume and cancel on an
external session (`POST /api/external/sessions`) and changed nothing:

- **pause** appended a temporary `*` breakpoint, but ingested events go through
  `Tracer.emit`, which never waits at a breakpoint (only `Tracer.checkpoint` does). The session
  never paused, and the stray breakpoint stayed in the snapshot's breakpoint list.
- **step** set `step_budget = 0`, which only `checkpoint` reads; **resume** set an event nobody
  waits on.
- **cancel** had no `s.task` to cancel.

The sidecar's Pause/Step buttons and the main UI's controls therefore gave no feedback. The docs
already call external ingestion telemetry-only; the API did not say so.

## Change

`backend/controls.py` decides whether a session can honour a command. A session is
telemetry-only when its first event is `agent.connected` with `payload.mode == 'telemetry-only'`,
which is exactly what `create_external` emits right after creating the session. The command
route checks this after the existing restored-trace check and answers 409 with
"External sessions are telemetry-only: …", the same status restored traces get. Unknown actions
still answer 400. Both UIs already show the response text of a failed command, so no frontend
change is needed.

## Trade-offs and assumptions

- Detection reads the first event instead of adding a session field, so it needs no storage
  schema change and works for sessions already in the database. It assumes nothing else can be
  the first event of an external session; `create_external` emits it before returning the id.
  A test pins that emit so the two stay in step.
- Cancel is refused too, rather than marking the session cancelled: the server cannot stop the
  remote harness, and the harness may keep sending events.
- Breakpoints can still be added to external sessions and still never fire. That is the same
  limitation, left for a follow-up so this change stays to the command route.
- Analysis sessions made by the trials and recorded-intervention routes have no task and no
  `agent.connected` event, so they are not covered here.

## Tests

`tests/test_telemetry_only_commands.py`: five tests without FastAPI (detection, non-external
sessions untouched, the no-op it replaces, route ordering, and the create_external emit) and one
HTTP test that needs FastAPI (CI).
