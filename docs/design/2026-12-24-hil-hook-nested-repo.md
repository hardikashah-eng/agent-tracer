# HIL hook: use load_project's root lookup for nested repos

Date: 2026-12-24 · Status: proposed

## Problem

`backend/hil/hook.py` decides whether a cwd is a HIL project with
`_has_config_above`, which looked for `.hil.json` in *every* parent directory.
`load_project` (via `config.find_root`) stops at the nearest directory that holds
`.hil.json` **or** `.git`. In a nested repository under a HIL project (a
submodule, a git worktree or a vendored checkout; `.git` may be a file) the two
disagree: the hook thinks the project is configured, `load_project` picks the
nested repo's root, finds no `.hil.json` there and raises. The PreToolUse hook
then blocks every push with "HIL gate could not run, push blocked: No HIL
config at …", and the Stop hook prints the same error on every finish.

## Decision

`_has_config_above` now asks `find_root` for the root and checks for
`.hil.json` there, so the hook gates exactly the projects `load_project` can
load. The function body is the only change (local import of `find_root`) so the
hunk stays clear of open PRs #115 and #190, which edit `run()`, the module
docstring and the import block.

## Alternatives considered

- Make `find_root` prefer a `.hil.json` above a `.git`. That would gate the
  nested repo with the outer project's config, whose `base_ref`, build command
  and paths describe a different repository, and it changes `config.py`, which
  four open PRs touch.
- Catch the "No HIL config" error in the hook and allow. Hides real
  misconfiguration in a configured project.

## Trade-offs

- A nested repo under a HIL project is no longer gated by the outer project's
  HIL config. That matches how the CLI and MCP server already treat it; give
  the nested repo its own `.hil.json` (or set `AGENT_HIL_CONFIG`, once #115
  lands) to gate it.
- A git worktree of the HIL project itself is gated only if `.hil.json` is
  present in the worktree (committed, or copied in).
