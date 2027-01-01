# Diagnosis: match removed instructions by content, not positional ids

Date: 2026-12-21
Status: Implemented (`backend/diagnosis.py`)

## Problem

`diagnose()` raises "Instruction absent from later prompt" when a system/developer
message of one `context.snapshot` is missing from the next. It compared message
**ids only**. `context.snapshot_context` gives a message without an id the default
`{role}-{index}`, so the id moves with the message's position:

- A developer reminder at index 2 that is still sent, but now at index 4, gets a new
  id (`developer-4`), so it was reported as removed (false finding).
- A different instruction landing at the same index reuses the old id, so a real
  removal was missed.
- Dropping the first system message shifts every later id, so the count of removed
  instructions was inflated.

## Decision

A system/developer message from the earlier prompt counts as still present when:

1. any message in the later prompt has the same text (the `content_hash` that
   `snapshot_context` records, or a SHA-256 of the content computed the same way), or
2. it has an explicit, non-positional id that the later prompt still carries.

Positional default ids (`id == f"{role}-{index}"` at that message's own index) are
matched by content only. The fix lives in `diagnosis.py`; `context.py`'s id scheme is
unchanged (an open PR edits that file).

## Trade-offs and assumptions

- An explicit id that survives with edited text is treated as an edit, not a removal,
  as before; `efficiency.analyze` already reports it as `message_modified`.
- A caller who passes an explicit id that happens to equal `{role}-{index}` at the same
  position is treated as positional; it still matches whenever its text is unchanged.
- Text match uses any role in the later prompt: an instruction moved into another role
  is treated as present. Whitespace or wording changes count as a different text.
- Duplicated instruction text is matched as a set, so dropping one of two identical
  copies is not reported.

## Tests

`tests/test_diagnosis_instruction_matching.py` builds snapshots through
`snapshot_context` (no FastAPI import). Three tests fail on main (shifted message
flagged, replaced-at-same-id missed, inflated count); two guard tests pin explicit-id
behaviour.
