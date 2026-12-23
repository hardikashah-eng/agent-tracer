# Context efficiency: flag an unused result when the same tool ran before

Date: 2026-12-24
Status: proposed

## Problem

`GET /api/sessions/{id}/efficiency` (`backend/efficiency.py`) reports `unused_tool_result`
when a `tool.after` result is never seen in a later model prompt. It checked this by tool
name only: any later prompt message with `category == 'tool'` and `source == <tool name>`
counted as "used". When an agent calls the same tool twice, the first result usually stays
in the message history, so it also "covers" the second call. A second result that the
agent dropped (truncation, a bug in prompt assembly) was never reported, which is exactly
the case the finding exists for.

## Change

`_attributed_results(events, snapshots)` decides which `tool.after` events a later prompt
carries:

1. An explicit link decides. A message's `source_event_seq` names the event; otherwise a
   message `tool_call_id` must equal the event's `call_id`. This is the same rule as the
   open diagnosis fix (#79) uses for `unattributed_result`.
2. A message with no link falls back to the tool name, but each message counts once. A
   message is identified by its tool name and content (`content_hash` from
   `snapshot_context`, else the content). It is given to the latest still-unattributed
   result of that tool before the prompt where it first appears. Two identical messages in
   one prompt count twice.

`analyze()` then flags every `tool.after` with a later snapshot that is not attributed. The
finding's fields and wording are unchanged.

## Trade-offs and assumptions

- Name fallback is still a heuristic. When two results of one tool arrive before one prompt
  and only one is in it, the older result is flagged; that matches sequential loops, where
  the newest result is the one the next prompt carries.
- A tool that returns the same content twice and whose prompt keeps only one copy now gets
  the second call flagged. That is the accurate reading: the second result added nothing to
  the prompt.
- A message whose content is rewritten between prompts (compaction) counts as a new message
  and can attribute an older result. This errs towards fewer findings, as before.
- The React Context Efficiency Analyzer in `frontend/src/main.jsx` has its own copy of the
  name-only check. It is not changed here because several open PRs edit that file; it is a
  follow-up.
