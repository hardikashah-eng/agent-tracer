# Context ablation leaves restored traces unchanged

## Problem
Restored traces (sessions reloaded after a restart, or imported from OTLP, Claude Code or
Codex logs) are read-only elsewhere: `POST /api/sessions/{id}/command` answers 409 "Restored
traces are read-only; start a new run" and external ingest answers 409 too.
`POST /api/sessions/{id}/experiments` did not check. Running the Context Influence Lab on a
restored trace appended a synthetic `experiment.completed` event and persisted it, which:

- made **Compare runs** report an `added` difference between two otherwise identical runs;
- moved the trace's `recorded_at` to now, so a retention window started again for an old trace;
- was silently dropped when an agent log was imported again (import replaces by stable id).

## Change
- New `backend/experiments.py` with `run_ablation(tracer, session, ...)`: the route's logic,
  testable without FastAPI. Restored session: compute and return the result with
  `recorded: false`, emit nothing. Live session: emit as before and return `recorded: true`.
- `backend/main.py` route calls it; 404 for a missing snapshot (`SnapshotNotFound`) and 422 for
  `ValueError` as before.

## Trade-offs and assumptions
- Chose "run but do not record" over a 409. The surrogate is deterministic for
  (snapshot, remove_ids, trials, seed), so nothing is lost by not storing it, and the lab keeps
  working on every trace after a restart and on all imported traces. A 409 would have matched
  the command route exactly but disabled the lab for most stored traces.
- `recorded` is a new key in the HTTP response only; the stored event payload is unchanged.
- Only `SnapshotNotFound` maps to 404, so a `KeyError` from `causal.experiment` keeps its
  current behaviour (an open PR handles that separately).
- No live viewer is told about an unrecorded run; restored traces have no running agent, and
  the caller gets the result in the response.

## Follow-ups
- Breakpoint add/remove still persist on restored traces; they are configuration, not trace
  events, so they were left alone.
- A recorded run still shows up as an `added` difference in Compare runs; recording ablations
  as separate analysis sessions (like trials and interventions) would remove that too.
