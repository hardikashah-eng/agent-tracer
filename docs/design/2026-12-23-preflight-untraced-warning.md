# Pre-edit gate: accurate warning for untraced edits below blocking_asil

Date: 2026-12-23. Scope: `backend/safety/preflight.py` (and the hook and `POST /api/safety/preflight` that call it).

## Problem

`preflight()` used one message for a missing requirement ID whatever the ASIL:
"`<path>` is ASIL QM code; the session must cite a requirement ID before editing it."
Below `blocking_asil` the same text went into `warnings` while `allowed` was `true`. So every edit to a QM or
unmapped file (README, build scripts, docs) told the agent and the user that a requirement ID was mandatory,
and then let the edit through. With `blocking_asil: B`, ASIL A files got the same contradiction.

The rule pack (`docs/ISO26262_RULE_PACK.md`) says QM requires no verification, coverage, review or
requirement-test link, and that below `blocking_asil` an untraced edit is a warning, not a block. The post-session
check matches that: TRACE-001 is a `warning` below `blocking_asil`.

## Change

- At or above `blocking_asil`: unchanged reason ("must cite a requirement ID before editing it"), edit refused.
- Below it: the warning now says the file's ASIL, that it is below `blocking_asil`, that the edit is allowed
  without a requirement ID, and that the session check will report it as untraced (TRACE-001).
- One sentence added to the "Pre-edit gate" section of `docs/ISO26262_RULE_PACK.md`.

## Trade-offs and assumptions

- The warning is kept, not dropped, for QM: the TRACE-001 finding still fires after the session, so warning up
  front is consistent and helps agents that want a clean report. Dropping it would hide that later finding.
- Only the missing-ID message changes. Warnings for unknown, unapproved or mis-allocated requirement IDs below
  `blocking_asil` were already factual and are unchanged.
- Any caller that matched the old warning text for non-blocking paths will see new text; `allowed`, `reasons`
  and the blocking message are unchanged.

## Tests

`tests/test_safety_preflight_untraced_warning.py` (no FastAPI import): QM, unmapped and below-blocking ASIL A
paths get the new warning; the blocking reason is unchanged; a cited ID clears the warning; `check_session`
reports TRACE-001 as a warning for the same edit; the Claude Code hook exits 0 with the new text.
