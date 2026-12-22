# Relative AGENT_HIL_CONFIG resolves against the project directory

Date: 2026-12-22 · Area: `backend/hil/config.py` (`load_project`)

## Problem

`load_project(cwd, env)` found the project root from `cwd`, but turned a
relative `AGENT_HIL_CONFIG` into `Path(explicit)`, which Python resolves
against the *process* working directory. So:

- `AGENT_HIL_CONFIG=c.json hil --cwd /repo status` run from anywhere but `/repo`
  failed with `No HIL config at c.json` although `/repo/c.json` exists.
- The MCP server (`AGENT_HIL_PROJECT=/repo`, launched by the editor from some
  other directory) failed the same way on every tool call.
- Worse, if the process cwd happened to hold a file of the same name, that
  other project's config was loaded silently, and `.hil/` state was written
  next to it.

## Decision

Resolve a relative `AGENT_HIL_CONFIG` against the `cwd` argument (resolved;
the process cwd when `cwd` is `None`, so the CLI without `--cwd` is unchanged).
Absolute paths are unchanged. `~` is expanded, because MCP `env` blocks are
not shell-expanded. The project root for an explicit config stays the
config's own folder, as before.

Alternatives considered:

- Resolve against the discovered root (`find_root`, the nearest `.git` or
  `.hil.json`) instead of `cwd`. Rejected: `--cwd repo/sub` with
  `AGENT_HIL_CONFIG=hil.json` should mean `repo/sub/hil.json`, like `git -C`.
- Fall back to the process cwd if the file is missing under `cwd`. Rejected:
  it keeps the silent wrong-project load.

## Compatibility

Anyone who relied on a relative path meaning "relative to where I launched
the process" while also passing a different `--cwd`/`AGENT_HIL_PROJECT` will
now get a "No HIL config at <abs path>" error naming where it looked. The
error now shows an absolute path.

## Tests

`tests/test_hil_config_paths.py` (stdlib only): relative file, subfolder,
decoy in process cwd, error message, absolute and `cwd=None` unchanged, `~`,
`hil --cwd`, and the MCP server via `AGENT_HIL_PROJECT`.
