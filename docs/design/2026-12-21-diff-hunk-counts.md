# parse_diff: read hunk bodies by their line counts

Date: 2026-12-21 · Status: proposed · Module: `backend/safety/extract.py`

## Problem

`parse_diff` turns a diff into `{path: (added, removed)}` for the ISO 26262 checker, the Claude Code
pre-flight hook and the HIL suggestion matcher. It skipped every line starting with `--- ` and
treated every line starting with `+++ ` as a new file header, even inside a hunk. Two content lines
collide with those prefixes:

- removing a line that starts with `-- ` (an Ada, SQL, Lua or Haskell comment) gives `--- ...`, so the
  removed line was dropped;
- adding a line that starts with `++ ` gives `+++ ...`, which opened a phantom file, and every later line
  of the hunk was charged to that phantom path (so a removed test assertion after it never reached
  TAMPER-003, and the hook saw a path that does not exist).

## Decision

Track the `@@ -a,b +c,d @@` counts (each defaults to 1 when omitted). While a hunk still owes lines,
`-`, `+`, ` ` and empty lines are content and `\ No newline at end of file` is skipped; file headers
are only recognised outside a hunk. Inside a `*** Update File:` section (apply_patch style, which has
no counts) only `*** ` lines are headers; `*** End Patch` and `diff --git` leave that mode.

Fallbacks keep hand-written diffs working:

- a diff with no numbered `@@` lines is parsed as before;
- a hunk that runs short (a line that is not `-`, `+`, ` ` or empty) ends and parsing falls back to the
  old header rules;
- a hunk that claims too many lines: a `---` / `+++` / numbered `@@` triple that would leave the hunk
  unfinished is read as the next file's headers. A triple that exactly finishes the hunk stays content,
  because then the following `@@` is a legitimate next hunk.

## Trade-offs

- An overcounted hunk followed by a lone `--- x` / `+++ y` pair with no `@@` after it is still read as
  content. Real tools always follow file headers with a hunk header, so this is left as is.
- A `*** Update File:` section that embeds unified `---`/`+++` headers would now read them as content.
  No known harness emits that mix.
- Deleted files (`+++ /dev/null`) still drop their removed lines, as before; see follow-ups.

## Follow-ups (not in this change)

- Charge a deleted file's removed lines to its `--- a/<path>` source, so deleting a test file counts its
  assertions.
- Infer NotebookEdit edits (`notebook_path`, `new_source`); needs a decision on how a single-cell
  replacement reports removed lines rather than looking like a full overwrite.
