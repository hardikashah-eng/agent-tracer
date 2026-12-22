# Redact `Session.state` like event payloads

Date: 2026-12-22 · Status: proposed

## Problem

`Tracer.emit` masks secrets in every event payload before it reaches SQLite or the UI
(`backend/redact.py`). `Session.state` skipped that step: `SQLiteStore.save_many` writes
the live `state` dict as is, and the session API (`snapshot()` in `backend/main.py`)
returns it as is. The built-in example agent puts the user's task text in
`s.state['task']`, so a credential pasted into a task was stored in clear in
`data/agent-tracer.sqlite3` and served by `GET /api/sessions/{id}`, while the
`agent.start` event for the same task showed `[REDACTED:...]`. That breaks the promise in
`redact.py`: "the original value never reaches SQLite or the UI".

## Change

- `Tracer.redacted_state(s)` returns a deep copy of `s.state` passed through
  `redact_value` with the tracer's configured mode (`secrets`, `strict` or `off`).
- `Tracer.persist` saves a shallow copy of the session whose `state` is that redacted copy
  (sessions with an empty state are saved unchanged, so the common path costs nothing).
- The session API's `snapshot()` returns `tracer.redacted_state(s)`.
- The agent keeps working on its own unmasked `s.state`; nothing it reads is changed.
- On start-up the tracer already re-persists every loaded session, so state that older
  versions stored in clear is rewritten masked the first time the new version starts.

## Trade-offs and assumptions

- Redaction lives in the tracer, not in `SQLiteStore`, because only the tracer knows the
  configured mode; the store stays a dumb serializer (and other storage backends proposed in
  open PRs get the fix for free).
- Each persist of a session with non-empty state deep-copies and scans that state. The
  example agent's state is a few hundred bytes; an agent that keeps large state pays a scan
  per event, the same cost event payloads already pay.
- `state` gets no `redacted` count field (events have one); the masks themselves show where
  something was removed.
- Restored sessions keep their unmasked state in memory until the process restarts; the API
  masks it on the way out, and the stored row is already rewritten masked.

## Limits and follow-ups

- `docs/REDACTION.md` could list `state` among the redacted fields; left out because two
  open PRs edit that file.
- The WebSocket stream sends events only (already redacted), so it needs no change.
