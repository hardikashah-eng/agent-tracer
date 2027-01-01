# Claude Code import: read a repeated record once

## Problem

Claude Code transcripts can hold the same record more than once: the same `uuid`, the same
`message.id` and the same `tool_use` blocks (seen after a session is resumed, and the reason
usage tools for these logs de-duplicate by message and request id). The importer merged usage
with `max`, so tokens were right, but it appended every `tool_use` block it read. A record logged
twice produced two `tool.before` events and two `tool.after` events with the same `call_id`, a
`tool_calls` list of `['Bash', 'Bash']`, the assistant text twice and, for a typed prompt, two
`user.message` events. Tool counts in the session list, the advisor and the MCP server doubled.

## Change

`backend/importers/claude_code.py`:

- A `user` or `assistant` record whose non-empty string `uuid` was already read is skipped.
- A `tool_use` block whose `id` was already seen is not added again, so a block re-logged under a
  new `uuid` still makes one tool call.

Records without a `uuid` are all kept, as before.

## Trade-offs and assumptions

- The first copy of a record wins. Copies are expected to be identical; if a later copy carried
  more (for example a final `stop_reason`), that would be lost for the skipped record. Usage and
  `stop_reason` from other lines of the same `message.id` still merge as before.
- Text re-logged under a new `uuid` is still appended twice; only tool calls are guarded by id,
  because tool ids are unique per call and text has no id.

## Tests

`tests/test_claude_code_duplicate_records.py` (no FastAPI import): two tests fail on main, one
guard test passes on both.
