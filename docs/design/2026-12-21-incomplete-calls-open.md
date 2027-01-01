# Count `.incomplete` calls as never finished (2026-12-21)

## Problem

The Claude Code, Codex and OTLP importers close a call that was still running when the
log ended with a `<family>.incomplete` event (`tool.incomplete`, `llm.incomplete`) and mark
the session `interrupted`. Two read paths treated that marker as a normal completion:

- `backend/overview.py` put it in the set of ended calls, so `open_calls` was 0 and the
  headline left out "N call(s) never finished", the one clause that says why the import
  was interrupted.
- `backend/usage.py` paired it as the call's end, so the call showed `open: false`, and its
  duration ran from the start to the log's last timestamp (the importer stamps the marker
  there). That made-up time went into `duration_ms` for the tool and the totals.

`backend/otlp_export.py` already treats the marker as "never finished" (no end time,
`agent_tracer.incomplete`), so the three views disagreed.

## Change

- Overview: `.incomplete` events no longer count as ends.
- Usage: the marker still pairs with its start (so it does not become a second, start-less
  call), but the call is reported `open: true` and `duration_ms: null`, adding nothing to the
  time totals.

## Trade-offs

- A marker still consumes its start in usage pairing. The alternative, ignoring the marker,
  would also leave the call open, but a marker without a `call_id` would then fall back to
  name-order pairing differently from today. Keeping the pairing keeps `end_seq` pointing at
  the marker.
- Time spent in a call that never finished is now not counted at all, rather than
  over-counted up to the log's end. Neither is exact; "unknown" is the honest choice and
  matches the OTLP export.

## Tests

`tests/test_incomplete_calls.py` (no FastAPI import) builds Claude Code and Codex logs with
an unfinished tool call and checks the overview row, the headline and the usage call.
