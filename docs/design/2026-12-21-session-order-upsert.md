# Keep session order when a saved session is updated

Date: 2026-12-21
Status: proposed

## Problem

`SQLiteStore.save_many` wrote rows with `INSERT OR REPLACE`. For a row whose `id` already
exists, SQLite's REPLACE conflict resolution deletes the old row and inserts a new one, which
gets a new `rowid`. `load()` returns rows `ORDER BY rowid`, so every save moved that session
after all sessions written before it. The tracer saves a session on every event, so after a
restart `Tracer.all()`, `/api/sessions`, `/api/overview` and the CLI readers that call
`store.load()` listed sessions in last-touched order rather than creation order, and the order
changed whenever an old session got a new event.

## Change

Write with an upsert that updates the row in place:

```sql
INSERT INTO sessions (id, body) VALUES (?, ?)
ON CONFLICT(id) DO UPDATE SET body = excluded.body
```

`id` is the table's `PRIMARY KEY`, and `body` is the only other column, so the update covers
every stored field. A new id still gets the next rowid; an existing id keeps its rowid.

## Trade-offs and assumptions

- UPSERT needs SQLite 3.24 (2018) or later. The project needs Python 3.10+, whose bundled
  SQLite is newer than that; a Python linked against an older system SQLite would raise
  `sqlite3.OperationalError` on the first save. An `INSERT OR IGNORE` plus `UPDATE` pair would
  work on any version but doubles the statements per save; the upsert was chosen as simpler.
- A session id repeated inside one `save_many` batch now keeps the first position and the last
  body. Before, it moved to the end. The tracer never passes duplicates.
- A session that was deleted (retention) and saved again gets a new rowid and goes last. That
  matches the old behaviour and is covered by a test.
- Databases written before this change keep whatever order they already have: the original
  creation order is not stored anywhere, so it cannot be recovered. From now on the order stops
  drifting.

## Not changed

- `SQLiteLedger.add` also uses `INSERT OR REPLACE`, but re-adding an entry moving it to the end
  matches `JSONLedger.add`, and `evaluate_ledger` sorts by `applied_at`, so it is left as is.
- The Postgres store in open PR #39 bumps `ord` on every upsert (`ord = excluded.ord`), which
  has the same last-write ordering. PR #39 also adds a cross-backend contract test that pins
  the old order (`test_load_order_follows_last_save_like_insert_or_replace`, and
  `test_save_many_keeps_the_last_copy_of_a_repeated_id`). The two branches merge without a
  textual conflict, but those two tests fail for the `sqlite` backend once both land. The fix
  for #39: leave `ord` out of the upsert's `DO UPDATE SET` list, keep a repeated id in its first
  position, and flip the two tests to expect creation order.

## Tests

`tests/test_storage_order.py` (no FastAPI import): save A then B, update A, reopen, expect A, B;
`save_many` updates in place; `Tracer.all()` order after a restart; a deleted session saved
again goes last.
