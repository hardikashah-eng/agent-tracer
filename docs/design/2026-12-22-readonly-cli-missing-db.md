# Read-only CLIs: a missing `--db` is an error, not an empty database

## Problem

The report and gate CLIs (`backend.usage`, `backend.safety`, `backend.perf`, `backend.advisor`,
`backend.otlp_export`) open `--db` with `SQLiteStore`, which is built for the server: it creates
the parent directories and the file, switches it to WAL and creates the `sessions` table. A
mistyped path therefore made a new empty database on disk and the CLI reported on zero sessions:

- `python -m backend.usage --db typo.sqlite3` printed a "0 calls" report and exited 0, so a CI
  job that tracks spend passed on nothing.
- `safety` and `perf` exited 2 but said "No sessions found", which points at the data, not the path.
- `advisor` exited 1 with the same message; `otlp_export --all` exported an empty document.
- Every one left `typo.sqlite3` (and any missing parent directories) behind.
- A path to a JSON file or a directory crashed with a `sqlite3` traceback.

`overview` and `labels` already refuse a missing path, and `trace_mcp` opens with `mode=ro`.

## Change

`backend/trace_db.py` adds `require_trace_db(path)`. It accepts `:memory:` and otherwise needs an
existing regular file whose first 16 bytes are the SQLite header; it raises `ValueError` with
"trace database not found", "is not a file" or "not a SQLite trace database". It reads at most
16 bytes and never creates or changes anything. Each CLI calls it before opening the store and
exits 2 with that message: `safety`/`perf` through their existing `error: ...` path, the others
through `parser.error`, matching how each already reports bad input. The path from
`AGENT_TRACER_DB` is checked too, since it names a database just as `--db` does.

## Trade-offs and assumptions

- **Check, then open with `SQLiteStore`, rather than open with `file:...?mode=ro`.** A read-only
  connection to a WAL database leaves `-wal`/`-shm` files beside it (it cannot checkpoint and
  remove them), while `SQLiteStore` cleans them up on close and is the loader every open PR
  already edits. Opening an existing Agent Tracer file read-write is the current behaviour; it
  only re-asserts WAL and `CREATE TABLE IF NOT EXISTS`, both no-ops on a file the tracer wrote.
- **A 0-byte file is rejected.** SQLite would treat it as an empty database, but no Agent Tracer
  database is 0 bytes and the old code would have written a table into it.
- **Unknown `--session` ids are unchanged.** `usage` still gives an empty report (exit 0) and
  `tests/test_usage.py` asserts that; `safety`/`perf` already exit 2 on no sessions;
  `otlp_export` already errors. Changing `usage` is a behaviour decision for a separate change.
- The check runs before the open, so a file deleted in between still reaches `SQLiteStore`;
  that race is not worth a second code path for a CLI.

## Follow-ups

- Once the usage-loader PR lands, `usage._read_bodies` could share one read-only loader with
  `safety._read_sessions` and `advisor._read_sessions` (three copies of the same block today).
- `overview` and `labels` use `Path.exists()`, so a directory still gives a `sqlite3` traceback;
  they could call `require_trace_db` as well.
