# Safety and perf gates: classify absolute edit paths against the project root

Date: 2026-12-23 · Scope: `backend/safety/manifest.py` (`classify_path`, new `relative_to_root`),
`backend/safety/extract.py` (`extract`) · Status: proposed

## Problem

Manifest patterns are repository-relative (`src/steering/*`). `classify_path` only strips a
leading `./` or `/`, so an absolute edit path such as `/work/app/src/steering/ctl.c` became
`work/app/src/steering/ctl.c`, matched no component and fell back to `default_asil` (QM).

Claude Code's `Edit` and `Write` tools always send absolute `file_path` values, and the
inference fallback turns those tool calls into edits. On main, a session whose only edit is an
ASIL D file at an absolute path gets verdict `pass` with no findings: no verification, coverage
or review is required because the change looks like QM code. The HIL perf gate shares
`extract`, so the same session reports `no_runtime_impact` and plans no HIL run.

The pre-edit hook already makes absolute paths relative to the project root
(`backend/safety/hook.py`, `_relative`); the after-session check did not.

## Change

- `relative_to_root(path, root)` returns an absolute `path` inside `root` as a relative path
  (after `normpath`, so `/root/./src/../src/a.c` works), and anything else unchanged. Windows
  drive paths use `/` and compare case-insensitively.
- `classify_path(path, manifest, root=None)` applies it before normalising. The extra argument
  is optional, so other callers (preflight, the hook) are unchanged.
- `extract` takes the root from `agent.start` payload `project_root` or `cwd`, then session
  metadata `project_root` or `cwd`. Imported Claude Code and Codex sessions already store `cwd`
  in metadata.

Edit paths in the report and in TRACE-002 scope checks are now repository-relative for these
sessions, which also makes scope globs match.

## Trade-offs and assumptions

- The session cwd is assumed to be the project root. If the agent was started in a
  subdirectory, paths are relative to that subdirectory and may still miss the manifest; that
  is no worse than before. Sessions can set `project_root` on `agent.start` to be exact.
- An absolute path outside the root is left as it was (default ASIL), matching main. Failing
  closed (treating unknown absolute paths as the highest ASIL) would be safer but would change
  verdicts for edits to temp files and generated code; left as a follow-up.
- POSIX paths compare case-sensitively; macOS default volumes are case-insensitive, so a cwd
  and a path that differ only in case would not match.
- Verdicts change for sessions that were wrongly passing: that is the point of the fix, but a
  re-run of old sessions can now fail.

## Follow-ups

- Report an `info` finding when an edit path is absolute and outside the root, so reviewers see
  that the path was not classified.
- The pre-edit hook and this function could share one helper once the open hook PR lands.
