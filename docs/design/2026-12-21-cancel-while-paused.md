# Clear the paused flag when a paused run is cancelled

## Problem

`Tracer.checkpoint` sets `paused=True` and `status='paused'` before it waits for a resume,
and only cleared them after the wait returned normally. Pressing **Stop** while a run sits at a
breakpoint or a step cancels the agent task inside that wait, so the clean-up never ran:

- `GET /api/sessions/{id}` and the WebSocket kept sending `paused: true` beside
  `status: 'cancelled'` (the sample agent's handler sets the status, not the flag).
- The UI keeps **Step** and **Resume** enabled from `paused`, so both stayed clickable on a
  stopped run and each answered 409 "Session already finished".
- `/api/sessions/{id}/diagnosis` reported the run as "cancelled (paused)".

Reproduction on `main`: start the sample agent with *Pause at agent start*, press Stop, then
read the session: `status='cancelled'`, `paused=True`.

## Change

`checkpoint` waits inside `try/finally`. The `finally` clears `paused` and, if nothing else has
set a status yet, moves `status` from `paused` back to `running`; the cancellation then
propagates as before, so the agent's own handler still records `agent.cancelled`. A normal
resume behaves exactly as before and still emits `debug.resumed`; a cancelled wait emits no
`debug.resumed`, because the run never resumed.

## Trade-offs and assumptions

- Status after a cancelled wait is set to `running` only while it still says `paused`; the
  owner of the run (the sample agent, or instrumented code) is assumed to set the terminal
  status, as the sample agent does. Code that swallows the cancellation keeps `running`, which
  is accurate: it is no longer paused.
- Temporary breakpoints and `step_budget` are left as they were. They no longer matter once the
  run is cancelled, and `/command` already refuses pause/step/resume on finished runs.
- `paused` is not persisted, so restored sessions were never affected; this is a live-session fix.

## Tests

`tests/test_cancel_while_paused.py` (plain `asyncio.run`, no FastAPI or pytest-asyncio):
cancel at the sample agent's start breakpoint, cancel after a step, and a resume guard. The
first two fail on `main`.
