# Tool-selection recommendations: count only the sessions the judge flagged

Date: 2026-12-22 · Status: proposed · Area: Harness Advisor recommendations (`backend/advisor/recommend.py`)

## Problem

`recommend()` sets `sessions_affected` for a cross-session finding to the length of the
finding's `sessions` list only when the detector is `high_error_rate`; every other cross-session
detector gets the full session count. The LLM judge's `tool_selection` finding also carries a
`sessions` list (the sessions with a confident "poor choice" verdict), but it fell through to
the full count.

Reproduced on main with four sessions that each call `grep_repo` once and a judge that flags
only the call in `s1`: the judge summary says 1 of 4 calls flagged, the evidence names only
`s1`, yet the recommendation reads "Affects 4/4 sessions" in Markdown, HTML, the JSON report
and the UI panel (all read `sessions_affected`).

## Change

- A module constant `SESSION_SCOPED_CROSS = ('high_error_rate', 'tool_selection')` names the
  cross-session detectors whose `sessions` list means "sessions where the problem was seen".
  Those use the list's length; the rest keep the full count.
- `dead_schema` stays on the full count on purpose: its `sessions` list names the sessions that
  *used* the tool, and its cost (schemas on every turn) reaches every session.

## Trade-offs and assumptions

- Ranking does not change: `tool_selection` priority is computed from `flagged / n` and
  severity, not from `sessions_affected`.
- Only sampled calls are judged (`--judge-max`), so the count is "sessions with a flagged
  sampled call", a lower bound. That is the same meaning the evidence list already had.
- An explicit allow-list was chosen over "use `sessions` whenever present" because the
  `dead_schema` list has the opposite meaning; a new cross-session detector has to opt in.

## Tests

`tests/test_advisor_judge_sessions_affected.py` (no FastAPI imports): an end-to-end run with a
fake judge (Markdown and HTML say 1/4) and a direct `recommend()` check that `tool_selection`
reads its list while `dead_schema` keeps the full count. Both fail on main.
