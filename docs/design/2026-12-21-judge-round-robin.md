# Judge sampling and verdict parsing (2026-12-21)

## Problem

`backend/advisor/judge.py` had two bugs that made the optional LLM judge report less than it should.

1. `_select_tool_calls` said it sampled "round-robin across sessions", but it walked sessions in order
   and cut the list at `max_tool_selection` (25). With 10 sessions of 5 tools each, only sessions 1-5
   were judged; sessions 6-10 never reached the judge.
2. Tool-selection verdicts were read with `bool(verdict.get('appropriate', True))`. Models often
   return `"false"` as a string; `bool("false")` is `True`, so a poor tool choice was recorded as
   appropriate and dropped from the `tool_selection` findings.

## Change

- Selection keeps the same two passes (failing calls first, then the first call of each tool per
  session) and the same one-call-per-(session, tool) rule, but each pass now interleaves sessions:
  pick 1 from every session, then pick 2 from every session, and so on, before cutting to the limit.
- A small `_as_bool` helper reads booleans, numbers and the strings true/false/yes/no/y/n/1/0
  (any case, trimmed). A missing value keeps the old default (`True`). Anything else raises, and the
  existing error path records it in `run.errors` instead of counting it as a pass.

## Trade-offs and assumptions

- Round-robin favours breadth over depth: a session with many distinct tools now gets fewer of them
  judged when the limit is tight. That matches the docstring and the purpose (cross-session findings).
- An unreadable `appropriate` value now produces a judge error rather than a silent "appropriate". This
  is stricter, but it is visible in the report and never breaks the deterministic analysis.
- Cache keys are prompt hashes, so cached verdicts stay valid; only which calls are asked about changes.

## Tests

`tests/test_judge_sampling.py` (no FastAPI import). Four of its five tests fail on main.
