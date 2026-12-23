# HIL wait: one note per farm outage, not one per poll

Date: 2026-12-22

## Problem

`wait()` in `backend/hil/core.py` treats a `HilError` with code 5 from `runner.status()` (farm
unreachable, or a non-refusal HTTP error from `HttpRunner`) as transient and keeps polling until the
timeout, as `docs/HIL_AGENT_LOOP.md` says. But it appended `str(exc)` to `notes` on every failed
poll. During a long outage (default `timeout_minutes` and `poll_seconds` give dozens to hundreds of
polls) the outcome carried the same line again and again: in `notes`, and once more per note as
`Note: ...` in `summary`. The CLI prints the summary and the MCP tool returns both, so an agent's
context filled with copies of one error.

The notes are not written to `.hil/state.json` (`State.save` stores `data` only), so the state file
does not grow; the growth is in the returned outcome and in memory for the length of the wait.

## Change

- Track whether `wait()` is inside an outage (a run of failed status calls). Add a note only on the
  first failed poll of an outage, and only if the same text is not already in `notes`.
- A successful status call ends the outage; a later outage with a new message is noted once more.
- Code 3 (farm refused) and other codes are still raised, unchanged.

This matches open PR #127, which notes a failed re-submit once per `wait()` call (`msg not in notes`).
The hunk is kept to the status `try` block so it does not touch #127's retry branch.

## Trade-offs and assumptions

- The note shows the first error of an outage. Later, different messages within the same outage
  (for example a 502 that turns into a 504) are not shown. Assumed acceptable: the note says the farm
  was unreachable; the exact last error is less useful than a readable summary.
- No count of failed polls is reported. Adding one would change the note text on every poll and
  break the plain `not in notes` dedupe shared with #127.
- A farm that flaps (fail, succeed, fail, ...) with a different message each time still adds one note
  per distinct outage. That is bounded by the number of real outages, not by the number of polls.

## Tests

`tests/test_hil_wait_outage_notes.py` (no FastAPI imports): a 200-poll outage ends with one note and
a pass; an outage past the timeout reports `pending`/5 with one note; changing 502 bodies in one
outage give one note; two outages with different messages give two notes, and a repeat of the first
message is not added again; a code-3 refusal still raises. The first four fail on `origin/main`.
