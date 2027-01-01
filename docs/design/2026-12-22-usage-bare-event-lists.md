# Usage CLI reads bare event lists (2026-12-22)

## Problem

`python -m backend.usage` had its own file reader. It treated every top-level list as a list of
sessions, so a bare event list (`[{"kind": "llm.before", ...}, ...]`) became one empty session per
event and the report said zero calls. The safety CLI reads the same file through
`backend.advisor.model.load_sessions` and checks it fine, so the two tools disagreed on one input.

## Change

- `_read_bodies` now calls `load_sessions`, the loader the safety CLI uses. A bare event list is one
  session named after the file stem (so `--session <stem>` picks it), not the loader's generic
  `session` name, which would collide across files.
- `{id, events}`, `[{id, events}, ...]` and `{sessions: [...]}` keep the ids they had; a session
  without an id is still `<stem>-<index>`.
- A file the loader does not recognise, or invalid JSON, now exits 2 with `error: ...` on stderr
  (the safety CLI's convention) instead of a traceback.

## Trade-offs and assumptions

- A dict without `events` or `sessions` used to count as an empty session; it is now rejected with
  exit 2. Such a file has nothing to report, and silently reporting zero was the bug's symptom.
- In a list of sessions, items without `events` are now skipped (the loader filters them) instead
  of counted as empty sessions.
- The import of `load_sessions` is local to `_read_bodies`, which keeps the module's import block
  untouched (an open PR edits it).

## Not changed

`--db` with a missing path and unknown `--session` ids still behave as before (separate issue).
