# Keep user text that shares a record with tool results (Claude Code importer)

## Problem

A Claude Code user record can hold `tool_result` blocks and `text` blocks together, for
example when the user types a note while a tool runs, or when Claude Code writes an
interrupt marker beside a rejected tool call. `claude_code.parse()` only looked at text when
a record had no tool results, so that text was dropped: no `user.message` event, and no
session goal when it was the first user text in the file (a file that starts mid-session).

## Change

- The user branch walks the record's blocks in order. Tool results are stored as before.
  Each run of consecutive text blocks becomes one event (blocks joined with a newline, as
  before for plain text records).
- A run that follows a tool result is held under that result's `tool_use_id` and emitted
  right after the result's `tool.after`/`tool.error`, so the timeline reads result, then
  text, then the next model call, even though they share one timestamp. A run before any
  result goes with the other user events. Runs whose result has no matching `tool_use` in
  the file are still emitted, before `agent.completed`.
- Text that is exactly Claude Code's interrupt marker (`[Request interrupted by user]` or
  `[Request interrupted by user for tool use]`) becomes `turn.aborted` with the marker as
  `reason`, the event the Codex importer already uses for an aborted turn, and never sets
  the goal. This also applies to a marker in a record of its own, which used to become a
  `user.message`.
- `isMeta` and `isCompactSummary` keep their old handling for text in any record.

## Trade-offs

- Ordering relies on the Timeline's tie-break (insertion order), not on new timestamps,
  so no event's time is changed.
- Interrupt markers are matched by text. If Claude Code changes the wording, they fall
  back to `user.message`, which is the old behaviour.
- Session status is unchanged: an interrupt marker does not mark the session cancelled.

## Tests

`tests/test_claude_code_mixed_user_text.py` (no FastAPI import): text after a result,
text between several results, interrupt markers, meta and blank text, and a result whose
`tool_use` is not in the file. Four of the five fail on main.
