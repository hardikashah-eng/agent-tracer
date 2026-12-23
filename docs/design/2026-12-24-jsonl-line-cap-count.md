# Importers: count every line dropped past the line cap

Date: 2026-12-24 · Scope: `backend/importers/common.py` (`read_jsonl`) · Status: proposed

## Problem

The Claude Code and Codex importers read logs through `read_jsonl`, which stops after
`MAX_LINES` (200,000) lines so one huge file cannot stall an import. When it stops, it
adds 1 to the skipped count and breaks. A 260,000-line session is imported from its first
200,000 lines with `metadata.skipped_lines == "1"`, the same value a single malformed
line gives. Nothing tells the user that 60,000 lines (and every call, tool result and the
final status they carry) were left out. Often the session then looks `interrupted`,
because tool calls opened before the cut have no result.

## Change

When the cap is hit, `read_jsonl` counts the remaining non-blank lines without parsing
them, and adds that to the skipped count. `skipped_lines` now says how much of the file
was left out. Blank lines are still not counted, which matches how they are treated below
the cap.

## Trade-offs and assumptions

- The rest of the file is still read (line by line, not parsed), so an over-cap file
  costs a sequential read to the end instead of stopping early. That is I/O only and
  much cheaper than parsing, and the file was opened to be imported anyway.
- The cap itself and what is imported below it are unchanged; only the reported count
  changes. No new metadata key, so the UI and stored sessions need no change.
- Over-long single lines (`MAX_LINE_BYTES`) were already counted one each; unchanged.

## Limits and follow-ups

- A truncated session can still be reported as `interrupted` because its last tool
  calls have no result in the imported part. Marking it `truncated` (a metadata flag
  the parsers set) would need edits in `claude_code.py` and `codex.py`, where several
  open PRs already change the same lines, so it is left for later.
- The line cap is not configurable.
