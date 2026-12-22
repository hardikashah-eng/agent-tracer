# Resync a live viewer that falls behind

## Problem

`Tracer.emit` hands each event to every WebSocket subscriber with `put_nowait` on a queue that
holds 2048 events. When a viewer cannot keep up (slow link, a laptop that slept with the socket
half open, large payloads, a burst from an instrumented harness), its queue fills and `emit`
drops it from `Session.subscribers`. Nothing told the viewer. The handler in `backend/main.py`
drained the stale backlog, then waited on an empty queue that no longer received events, waking
every 30 seconds only to check that the session still existed. The socket stayed open, so the
UI kept showing "WebSocket connected" while the timeline, status pill and pause state froze.
Only a page reload recovered.

Other viewers were never blocked (`put_nowait` does not wait), so the fault was silence, not
head-of-line blocking.

## Change

- `backend/tracer.py`: on `QueueFull`, `emit` still unsubscribes the queue, then empties it and
  puts one `SUBSCRIBER_RESYNC` marker in it. The marker is a module-level sentinel object, never
  an event, so it cannot be confused with captured data.
- `backend/main.py` (`/ws/sessions/{sid}`): when the handler reads the marker it builds a full
  snapshot, adds its queue back to the subscribers and sends `{'type': 'snapshot', ...}`. Both
  front ends (`main.jsx`, `sidecar.jsx`) already replace their event list on a snapshot message
  and drop events whose `seq` they already hold, so no front-end change is needed.

The snapshot is built and the queue re-added in the same synchronous step, before the first
`await`, so no event can fall between them on the event loop.

## Alternatives considered

- **Close the socket (e.g. code 1013) and let the client reconnect.** Both bundled front ends
  reconnect after about a second and get a snapshot, but other clients may not reconnect, and
  the viewer sees a "Disconnected" flicker. Resending in place costs the same snapshot without
  the reconnect.
- **Unbounded queues.** A stuck viewer would hold every event in memory for the life of the
  socket.
- **Drop only the oldest events.** The viewer would have a silent gap in its timeline.

## Trade-offs and limits

- A viewer that stays slow can cycle overflow, snapshot, overflow; each snapshot carries every
  event of the session, as a reconnect would.
- The marker is only signalled for queues with a bound (`maxsize > 0`); unbounded queues never
  overflow.
- `emit` called from a thread other than the event loop's still uses `asyncio.Queue` without
  `call_soon_threadsafe`; that is unchanged here.
