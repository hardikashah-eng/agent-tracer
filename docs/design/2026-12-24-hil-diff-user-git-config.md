# HIL diff ignores the user's git diff config

Date: 2026-12-24
Status: implemented

## Problem

`backend/hil/workspace.py:snapshot()` runs `git diff --cached` and hands the text to two readers:

- `safety.extract.parse_diff()` keys each file on its `+++` path, stripping only a `b/` prefix. The perf
  manifest matches those paths to HIL tasks, so the path decides the impact score and the HIL plan.
- `hil.patcher.verify()` replays the diff in a throwaway worktree with `git apply`, which strips one
  leading path component (`-p1`).

`git diff` reads the developer's own git config. Two common settings broke both readers:

| Config | Diff headers | Effect |
| --- | --- | --- |
| `diff.mnemonicPrefix=true` | `--- c/src/x.c` / `+++ i/src/x.c` | paths become `i/src/x.c`, match no task: a heap allocation in a 10 ms brake task scored 0.0 / tier `low` instead of 0.366 / `medium` |
| `diff.noprefix=true` | `--- src/x.c` / `+++ src/x.c` | `git apply` strips `src/`, so every `verify` (and `apply_patch` re-check) fails with "Could not reproduce the current change in a worktree" |

## Decision

Pin the diff's shape on the command line, where it overrides config:
`--no-color --no-ext-diff --no-textconv --src-prefix=a/ --dst-prefix=b/ --unified=3`
(`DIFF_FLAGS` in `workspace.py`). `--src-prefix/--dst-prefix` work on every supported git, unlike
`--default-prefix` (git 2.41+), and also beat `diff.srcPrefix`/`diff.dstPrefix` (git 2.45+).

## Alternatives considered

- Run git with `GIT_CONFIG_GLOBAL=/dev/null` / `GIT_CONFIG_NOSYSTEM=1`: also drops settings the snapshot
  needs (`safe.directory`, `core.autocrlf`, `core.excludesFile`), and repo-local config still applies.
- Teach `parse_diff()` every prefix style: it cannot tell `noprefix` `b/x.c` from a real `b/` directory,
  and `verify()` would still need `-p0` vs `-p1` detection.

## Trade-offs

- `--no-textconv`: a file with a textconv driver now shows its raw bytes (or "Binary files differ")
  rather than the converted text. Converted text could never be replayed by `git apply`, so this is the
  safe side.
- `--no-ext-diff` and `--no-textconv` are defensive: on git 2.43 in this sandbox neither
  `diff.external` nor a `diff.<driver>.command` changed `git diff --cached` output, so no test covers them.
- `diff.relative` is left alone: `snapshot()` runs at the project root, so relative paths already match
  how `enclosing_functions()` resolves them.

## Tests

`tests/test_hil_diff_user_config.py` sets the config inside a temp repo (no `-c` overrides) and checks the
headers, `parse_diff()` keys, `core.check()` impact under `mnemonicPrefix`, and `verify()` under `noprefix`.
Four of its five cases fail on main.
