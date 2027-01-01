# Postgres storage (team cloud mode)

agent-tracer stores traces in a SQLite file by default. For a shared server (one
agent-tracer that a team's agents report to), point it at Postgres instead:

```bash
pip install 'agent-tracer[postgres]'          # adds psycopg 3 and psycopg-pool
export AGENT_TRACER_DB='postgresql://tracer@db.internal:5432/traces?sslmode=require'
export PGPASSWORD=...                          # or ~/.pgpass; keep the password out of the URL
agent-tracer serve --host 0.0.0.0 --allow-remote
```

`agent-tracer serve --db postgresql://...` works too, but a password in a command line shows
up in process listings, so prefer `PGPASSWORD` or `~/.pgpass` (psycopg reads every libpq
environment variable). The startup line prints the URL with any password masked.

Nothing changes for SQLite users: any `AGENT_TRACER_DB` that does not start with
`postgresql://` or `postgres://` is a SQLite path, exactly as before, and the driver is
never imported.

## What it needs

- PostgreSQL 13 or newer (CI runs 16). The user needs `CREATE` on the target schema the
  first time, to create the tables; after that, `SELECT, INSERT, UPDATE, DELETE` on the tables and
  `USAGE` on their sequences are enough.
- The `postgres` extra. Without it, a Postgres URL fails at startup with a message that
  names the extra.
- To keep the tables in their own schema, add it to the URL:
  `postgresql://tracer@db/traces?options=-csearch_path%3Dagent_tracer` (create the schema first).

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `AGENT_TRACER_DB` | `data/agent-tracer.sqlite3` | SQLite path, or a `postgresql://` URL |
| `AGENT_TRACER_PG_POOL_MIN` | 1 | connections kept open |
| `AGENT_TRACER_PG_POOL_MAX` | 5 | most connections at once (sessions, labels and ledger share one pool) |
| `AGENT_TRACER_PG_TIMEOUT` | 30 | seconds to wait for a connection, and the connect timeout |

The server is still one process with one worker (see "Operating limits" in
GETTING_STARTED.md): it keeps live sessions in memory and the tracer serializes writes, so
a small pool is enough. Do not run two servers against one database yet; see the design
note for why and what is planned.

## Tables

Created on first start, and upgraded on later starts, by numbered migrations
(`backend/sql_schema.py`). The version is in `agent_tracer_schema`; a server refuses a
database written by a newer agent-tracer instead of guessing.

| Table | Holds |
| --- | --- |
| `agent_tracer_sessions` | one row per session: status, last activity, event count, and the rest of the snapshot as JSON text |
| `agent_tracer_events` | one row per event, appended as it happens: JSON body plus indexed `seq`, `ts`, `kind`, `name`, `call_id`, `parent_call_id` |
| `agent_tracer_labels` | human labels (docs/LABELS.md) |
| `agent_tracer_ledger` | Harness Advisor ledger entries |
| `agent_tracer_schema` | applied migrations |

Bodies are stored as JSON text, not JSONB, so key order and `\u0000` escapes in tool output
come back exactly as written.

## What still reads SQLite only

The server (UI, API, WebSocket, labels, ledger) uses Postgres. These command-line tools
still open a SQLite file; given a Postgres URL they stop with an error and create no files: `python -m backend.usage`, `backend.overview`, `backend.labels`,
`backend.otlp_export`, `backend.safety`, `backend.advisor`, and the read-only trace MCP
server (`backend.trace_mcp`). Use the HTTP API against the server for the same data, or
see the follow-ups in the design note.

## Backups and retention

Back up with `pg_dump -t 'agent_tracer_*'`. `AGENT_TRACER_RETENTION_HOURS` works as with
SQLite: expired finished sessions are deleted from both tables. Labels of deleted sessions
are removed when labels are next listed, as with SQLite.

## Run the storage tests on Postgres

```bash
docker run --rm -d --name tracer-pg -e POSTGRES_PASSWORD=pw -p 5432:5432 postgres:16
pip install -r requirements.txt -e '.[postgres]'
AGENT_TRACER_TEST_PG=postgresql://postgres:pw@localhost:5432/postgres \
  python -m pytest -q tests/test_storage_backends.py -rs
```

Every test gets its own schema and drops it afterwards. Without `AGENT_TRACER_TEST_PG` the
Postgres cases are skipped; the SQLite cases, and the Postgres store classes running on
SQLite, always run. CI runs all three in the `storage on postgres 16` job.

## Validate a 100,000-span run in the UI (TRC-08)

The goal: a session with 100,000 spans loads in the UI without timeouts. This needs a
browser, so it is a manual check.

1. Start Postgres and install the extra (as above), then write a 100,000-span session
   (200,000 events) and time it:

   ```bash
   export AGENT_TRACER_DB=postgresql://postgres:pw@localhost:5432/postgres
   python tools/span_load.py --spans 100000 --live 500
   ```

   It prints the batch write time, the median and p95 time of each live one-event save on
   top of the 100,000 spans, and the reload time. Live saves should stay in single-digit
   milliseconds: only the new event is written.
2. Start the server on the same database and note how long startup takes (it loads every
   session into memory): `time agent-tracer serve` and wait for the `traces:` line, or
   watch the log.
3. Fetch the session over HTTP and time it:

   ```bash
   SID=$(curl -s localhost:8000/api/sessions | python -c 'import json,sys; print(max(json.load(sys.stdin), key=lambda s: s["events"])["id"])')
   curl -s -o /dev/null -w '%{http_code} %{size_download} bytes in %{time_total}s\n' localhost:8000/api/sessions/$SID
   ```

4. Open `http://localhost:8000/`, select the session, and with the browser's network and
   performance panels open, check: the WebSocket snapshot arrives, the timeline and flame
   chart render, scrolling stays responsive, and nothing in the console reports a timeout.
5. Record the numbers from steps 1 to 4 (machine, Postgres location, browser) in the PR or
   the release notes.

Pass: steps 3 and 4 finish without an HTTP, WebSocket or browser timeout. If the browser
is the slow part, that is UI work (windowing the event list), not storage.
