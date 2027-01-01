# overview and labels CLIs: reject a --db that is not a SQLite file

Date: 2026-12-22

## Problem

`python -m backend.overview` and `python -m backend.labels` checked only `Path(db).exists()`.
A path that exists but is not a SQLite database went straight to `sqlite3`:

- a folder (`--db data/`) ended in `sqlite3.OperationalError: unable to open database file`;
- a JSON export or any other file ended in `sqlite3.DatabaseError: file is not a database`;
- an empty file opened as an empty database, and the read-only command wrote the
  `sessions` / `labels` schema into it, then reported zero sessions.

## Change

Each CLI reads the first 16 bytes of the path and requires the SQLite header
(`SQLite format 3\0`) before opening it. Anything else is an argparse usage error
(exit 2, `not a SQLite trace database file: <path>`). The check creates and changes nothing.
The missing-file message is unchanged.

## Trade-offs and assumptions

- The ~10-line helper is duplicated in `overview.py` and `labels.py` rather than shared.
  Open PR #119 adds `backend/trace_db.py` with `require_trace_db` (same header rule);
  adding that file here would collide with it. Once #119 lands, both CLIs can call it and
  drop their copy.
- An empty file is rejected, matching #119. A brand-new store is made by the server, not
  by these read-only commands.
- `AGENT_TRACER_DB=':memory:'` still fails the existing "no trace database" check, as before:
  an in-memory store holds nothing for these commands to report.
