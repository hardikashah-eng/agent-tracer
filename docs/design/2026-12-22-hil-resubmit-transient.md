# HIL wait: a farm blip during the rig-failure re-submit is transient

Date: 2026-12-22

## Problem

`docs/HIL_AGENT_LOOP.md` says "An unreachable farm is treated as transient until the timeout."
`wait()` in `backend/hil/core.py` honoured that for `runner.status()` (a `HilError` with code 5 becomes a
note and the loop keeps polling), but not for the `runner.submit()` that re-runs a job after a rig
failure (`infra_error`). A timeout, connection refusal or 5xx from the farm at that moment escaped
`wait()`, so `hil run` / `hil wait` / `hil poll` stopped with an error instead of continuing to the
timeout and reporting `pending` (exit 5).

## Change

Wrap the re-submit in the same rule as the status call:

- code 5 (`HttpRunner` uses it for unreachable / non-refusal HTTP errors): record a note, leave
  `attempts`, `current` and `history` untouched (no job was placed), save state, keep polling. The next
  poll sees the same failed job and tries the re-submit again; at the deadline the outcome is `pending`.
- any other code (3 = the farm refused, e.g. budget or 429): still raised, unchanged.
- the note is added once per `wait()` call, not once per poll, so a long outage does not flood output.

## Trade-offs

- A 5xx after the farm already accepted the job would place a duplicate run on the next try. The
  runner protocol has no idempotency key, so this cannot be fixed here; it was already possible on the
  next `hil wait` before this change.
- The failed re-submit does not count as an attempt, so an outage cannot burn the `retries` allowance.

## Tests

`tests/test_hil_resubmit_transient.py` (no FastAPI imports): a single blip is noted and the run still
passes with 2 attempts; a blip that lasts past the timeout reports `pending`/5 with attempts unchanged;
a code-3 refusal still raises.
