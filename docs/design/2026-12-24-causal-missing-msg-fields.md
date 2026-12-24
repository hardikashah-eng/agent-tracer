# Context Influence Lab: snapshots whose messages lack `id` or `role`

Date: 2026-12-24 · Status: proposed

## Problem

`POST /api/external/sessions/{sid}/events` stores a `context.snapshot` payload
exactly as the harness posted it. The README asks for "stable message IDs" but
nothing validates them, and `backend.context.snapshot_context()` itself treats
`id` and `role` as optional (it fills `role-<index>` and `unknown`).
`backend/causal.py` instead indexed `msg['id']` and `m['role']` directly, so one
message without an id made `GET /api/sessions/{sid}/provenance` and
`POST /api/sessions/{sid}/experiments` fail with an unhandled KeyError (HTTP
500) for the whole session. Numeric ids were also compared raw in the ablation,
so `remove_ids: ["1"]` passed validation, removed nothing and skipped the
system/developer guard.

## Decision

Add `snapshot_messages(snapshot)` in `causal.py`. It returns copies of the
snapshot's messages with the same defaults `snapshot_context()` uses: role
`unknown` when missing or empty, id `str(id)` or `<role>-<index>` when missing
or null. Non-object entries and a missing/non-list `messages` are skipped.
Both `provenance()` and `experiment()` read messages only through it, so the
ids shown in the graph are the ids the ablation accepts. A snapshot with no
messages now gives the existing 422 ("Unknown message IDs") instead of a 500.

## Trade-offs

- Index-based ids are only stable while message order is stable; a harness
  that inserts messages shifts later ids. That matches `snapshot_context()` and
  is why the README still asks for explicit ids.
- Rejecting such events at ingest (422) was the alternative. It would break
  harnesses that already post them and still leave stored sessions failing.
- PR #68 makes the same id-string fix inside `experiment()`; this change sits
  in different hunks and the two merge cleanly (string ids are idempotent).

## Follow-ups

`backend/efficiency.py` has the same `m['id']` indexing (GET `/efficiency`);
left alone here because open PRs touch that file.
