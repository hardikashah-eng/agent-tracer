# Safety hook: match paths against the project root, not the agent's cwd

## Problem

`python -m backend.safety.hook` is the Claude Code `PreToolUse` gate that blocks an edit to
safety-related code unless the session cites a requirement. It made every edited path
relative to the hook input's `cwd` and matched that against the manifest's component
patterns, which are repository-relative (`src/brake`).

Claude Code's `cwd` follows the agent's shell. After the agent runs `cd src`, an edit to
`<repo>/src/brake/torque.c` became `brake/torque.c`, matched no component, fell back to the
default ASIL (QM) and was **allowed without a requirement**. The gate failed open. The same
happened when `CLAUDE_PROJECT_DIR` was set, because `cwd` took precedence over it, and for
relative paths in `apply_patch` input, which are relative to the cwd. `.agent-safety.json`
was also looked up in the cwd, so a session's cited IDs went missing after a `cd`.

Reproduction on `main` (manifest `{"components": [{"name": "brake", "asil": "B", "paths": ["src/brake"]}]}`):

| Hook input | Before | After |
|---|---|---|
| `cwd=<repo>`, edit `<repo>/src/brake/torque.c` | blocked | blocked |
| `cwd=<repo>/src`, `CLAUDE_PROJECT_DIR=<repo>` | allowed (QM) | blocked (ASIL B) |
| `cwd=<repo>/src/brake` inside a git checkout | allowed (QM) | blocked (ASIL B) |
| `cwd=<repo>/src`, patch `*** Update File: brake/b.c` | allowed (QM) | blocked (ASIL B) |

## Design

`backend/safety/hook.py`:

- `_project_root(cwd, env)` picks the directory manifest paths are relative to:
  `CLAUDE_PROJECT_DIR` when set (Claude Code sets it for hooks), else the nearest ancestor of
  `cwd` (itself included) that holds `.agent-safety.json` or `.git`, else `cwd`.
- `_relative(path, root, cwd)` resolves a relative tool path against `cwd` first, then makes
  it relative to the root. Absolute paths behave as before.
- `.agent-safety.json` is read from the root.

`preflight`, the manifest and the post-hoc rules are unchanged.

## Trade-offs and assumptions

- The `.git` walk picks the *nearest* checkout. In a submodule or nested repository it stops
  at the inner root; Claude Code users are unaffected because `CLAUDE_PROJECT_DIR` wins.
  A project with no `.git` of its own inside a home directory that is a git repository would
  resolve to the home directory; adding `.agent-safety.json` to the project, or setting
  `CLAUDE_PROJECT_DIR`, pins the root.
- When nothing marks a root and `CLAUDE_PROJECT_DIR` is unset, behaviour is unchanged (the
  cwd is the root).

## Tests

`tests/test_safety_hook_root.py` (no FastAPI): subdirectory cwd with `CLAUDE_PROJECT_DIR`,
subdirectory cwd inside a git checkout, relative patch paths, `.agent-safety.json` from the
root, and the unchanged root-cwd behaviour. The first four fail on `main`.
