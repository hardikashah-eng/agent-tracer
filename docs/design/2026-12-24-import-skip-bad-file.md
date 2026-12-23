# Importers: one malformed log no longer stops the whole import

Date: 2026-12-24 · Scope: `backend/importers/__init__.py` (`parse_file`), `backend/importers/common.py` (`read_jsonl`) · Status: proposed

## Problem

`import_paths` parses every discovered log, collects the sessions in one batch and stores
the batch at the end. It skips a file only when parsing raises `OSError`, `ValueError` or
`RecursionError`. Three kinds of odd-but-readable input escaped that and aborted the run, so
**nothing** was stored, not even the logs that parsed fine, and the CLI ended in a traceback:

1. Valid JSON with types the format never uses, such as a dict or list where an id string
   belongs (`tool_use.id`, `tool_use_id`, `message.id`, Codex `call_id`) or a number where text
   belongs. The parsers use these as dict keys or join them as strings: `TypeError`.
2. `NaN`, `Infinity`, `-Infinity` or an overflowing number such as `1e999`. Python's `json`
   accepts them, the parsers keep them in tool arguments, and `SQLiteStore.save_many` (which
   dumps with `allow_nan=False`) raises `ValueError` for the whole batch at store time.
3. A line nested deeper than the JSON decoder's recursion limit. `read_jsonl` only caught
   `ValueError`, so the `RecursionError` escaped from `detect()` during discovery, where
   nothing catches it.

## Change

- `parse_file` re-raises any other parser exception as `MalformedLog`, a `ValueError` subclass
  whose message names the file and the original error (kept as `__cause__`), and logs one
  warning with the path. `import_paths` already counts a `ValueError` as `failed` and moves on,
  so the CLI reports it in "N unreadable" and the other files are stored.
- `read_jsonl` rejects non-finite numbers (`parse_constant`, `parse_float`) and catches
  `RecursionError`, so such a line is dropped and counted in `skipped_lines` like any other bad
  line, and the rest of that session still imports.

## Trade-offs and assumptions

- The fix sits in `parse_file` and `read_jsonl`, not in the `try` inside `import_paths`,
  because open PR #40 rewrites `import_paths`; its new `_sessions` helper catches the same
  three exception types, so the fix carries over to it unchanged.
- Catching every `Exception` from a parser also hides a real parser bug as one "unreadable"
  file. The warning names the exception type and the path so such a bug stays visible.
  `MemoryError` is not converted.
- A non-finite number drops its whole line (for example one assistant record), not just the
  value. Real Claude Code and Codex logs are written by JSON encoders that cannot emit these
  values, so this only affects hand-edited or foreign files. Replacing the value with `null`
  would keep more but silently change the data.
- `parse_float` runs a Python function per float, a small cost; these logs hold few floats.

## Limits and follow-ups

- The import still stores in one batch at the end; a failure inside `save_many` for any other
  reason would still lose the whole run. Storing per file, or in chunks, is a follow-up.
- `stats` reports failed files only as a count; the paths are in the warning log. A `failures`
  list in `stats` (and `--json`) would need edits in `import_paths`, which #40 rewrites.
