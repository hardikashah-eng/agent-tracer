# Context efficiency: shifted default ids are not edits

Date: 2026-12-21
Status: proposed (draft PR)

## Problem

`snapshot_context` gives a message without an `id` the default `{role}-{position}`.
`efficiency.analyze` treated the id as the message's identity across snapshots. When
the start of a prompt is dropped (sliding window, truncation, compaction), every kept
message moves up and takes an id that an older, different message had. Then:

- each kept message was reported as `message_modified`;
- `context_removed` named the kept messages whose old ids no longer appear, and
  missed the messages that were really dropped;
- a large tool output that stayed in the prompt was reported as `large_tool_output`
  again whenever its id changed.

## Change

`analyze` now pairs the messages of each snapshot with those of the previous one
(`_align`) in three passes:

1. same id and same content (unchanged);
2. same content under another id (moved);
3. same id, other content (modified).

Unpaired previous messages are `context_removed`. A message is `message_modified`
when it was paired in pass 3, or when it is unpaired, its id was absent from the
previous prompt and it differs from what that id last held (an older message coming
back changed, as before). `large_tool_output` fires only for unpaired tool messages.

`context.py` is unchanged, so stored ids, causal ablation and the UI see the same ids.

## Trade-offs and assumptions

- Content is the identity signal when ids disagree. Two messages with identical text
  are interchangeable; pairing takes the earliest free one.
- With explicit ids, a message whose id changes but whose text stays the same is now
  read as moved, not as removed plus new.
- When an edit coincides with a shift (summary written into the slot a dropped message
  had, with the same role), pass 3 still reports `message_modified`: without a caller
  id there is no way to tell a replacement from an edit.
- A new large tool output that lands on an id whose old message was dropped is paired
  in pass 3 and not reported as large. Stable caller ids avoid this.

## Not changed

Default ids in `context.py` stay position-based (open PR #75 edits that function).
Content-derived default ids would fix this at the source for every consumer, including
`diagnosis.py`'s instruction-removed rule, but change ids that saved traces and the
ablation endpoint already use; left as a follow-up.
