# Text-editor `view` calls are not file edits

Date: 2026-12-21 · Area: `backend/safety/extract.py` (edit inference)

## Problem

Without explicit `file.edit` events, the ISO 26262 checker infers edits from tool calls whose
name looks like an editing tool (`EDIT_TOOL`). Anthropic's text editor tool
(`str_replace_based_edit_tool`, formerly `str_replace_editor`) and OpenHands' editor use one tool
name for every sub-command, including the read-only `view`. A `view` call has a `path` but no
content, so it fell through to the "overwrite with unknown content" branch and became an edit.

Effect for users: opening a safety-relevant file after review made the review and every
verification "stale" (REVIEW-001, VERIF-001 blockers, verdict `fail`), and a session that only
read code was reported as changing code instead of `no_code_changes`.

## Change

`_is_read_only_editor_call` skips edit inference when an edit-named tool's `command` argument is a
read-only sub-command (`view`, `read`, `show`, `cat`, `list`, `ls`, `search`, `find`; trimmed, case
insensitive). Such a call then falls through to the verification branch, which ignores it because
no verification pattern matches. `create`, `str_replace`, `insert` and `undo_edit` are still edits.

## Trade-offs and assumptions

- Matching is on the exact sub-command word, not on a substring, so a shell command such as
  `cat x | tee y` in a tool that happens to be edit-named is not skipped.
- The read-only list is a fixed allow-list; an editor with another read verb still produces a
  (conservative) false edit, which errs on the side of more checks, not fewer.
- `undo_edit` stays an edit with unknown content, since it does change the file.

## Tests

`tests/test_safety_editor_view.py` (no FastAPI import): view after review keeps `pass`; a
view-only session is `no_code_changes`; editor write commands and shell verification are
unchanged. The first two fail on `main`.
