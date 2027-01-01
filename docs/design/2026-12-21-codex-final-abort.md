# Codex sessions are cancelled only when their last turn was aborted

Date: 2026-12-21 · Status: proposed

## Problem

`backend/importers/codex.py` set `aborted = True` on any `turn_aborted` event and
then gave the whole session the status `cancelled`. A user who pressed Esc on one
turn, re-prompted and let the next turn finish got a `cancelled` session ending in
`agent.cancelled`. That status feeds:

- `backend/advisor/metrics.py` `session_success`: `cancelled` counts as a failed
  session, so success rates and per-task outcomes were too low for Codex users.
- `backend/overview.py`: the row read "Cancelled after …", `--status cancelled`
  matched it and `--status completed` hid it; `by_status` totals were off.
- `backend/diagnosis.py` and the UI pills see the same status.

The Claude Code importer already derives status from how the session ended
(open tools at the end → `interrupted`, else `completed`), and the tracer's
terminal statuses describe the end of a run, so "status reflects how the session
ended" is the existing intent.

## Change

`aborted` now means "the latest turn ended in `turn_aborted`". Any model call that
closes after the abort (an `llm.after`, from `token_count` or the end of a reply)
clears it. The abort handler closes the in-flight call first and sets the flag
after, so a partial reply cut off by the abort does not clear it.

Status order is unchanged: open tool calls → `interrupted`, else final abort →
`cancelled`, else `completed`. The `turn.aborted` event stays on the timeline.

## Trade-offs and assumptions

- A new user prompt after an abort with no model reply before the log ends keeps
  the session `cancelled`: nothing completed after the abort.
- "Completed after" means a model call closed. Codex's `task_complete` event is
  not used; the fixtures and parser do not read it today.
- Re-importing changes the status of already-imported Codex sessions whose file
  changes; unchanged files are skipped by the importer, so old rows keep their old
  status until the file grows or the DB is rebuilt.

## Tests

`tests/test_codex_abort_status.py` (no FastAPI imports): abort then completed turn
→ `completed` (fails on main); final abort → `cancelled`; abort followed only by a
prompt → `cancelled`; partial reply then abort → `cancelled`; open tool still wins
→ `interrupted`; the recovered session counts as a success in advisor metrics and
is not matched by the overview's `cancelled` filter (fails on main).
