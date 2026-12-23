# HIL suggest: keep LLM patches written without `a/`/`b/` prefixes

## Problem

`hil suggest --llm` asks a model for a unified diff and checks it with `git apply --check` in a throwaway
worktree. `git apply` strips one leading path component by default (`-p1`). Models often answer in plain
`diff -u` style (`--- src/brake/torque.c`), even though the prompt asks for `a/`/`b/` headers. Git then
looks for `brake/torque.c`, the check fails, and a correct patch is counted in `llm_patches_dropped` and
never shown. Nothing tells the agent why.

## Change

`patcher.propose` passes each model diff through a new `with_git_prefixes()` helper before it is verified
or saved:

- If no `---`/`+++` header carries an `a/` or `b/` prefix, add them (`/dev/null` stays as is). A
  symmetric `diff --git X X` line becomes `diff --git a/X b/X`. Tabs and `diff -u` timestamps after a
  path are kept.
- Only file headers change. Lines inside a hunk are skipped by counting the `@@` line counts, so a
  removed line such as `--- old` is left alone.
- A diff that already has prefixes, or that is not a diff, comes back unchanged.

The normalised diff is what `verify` checks and what `write_patches` saves to `.hil/suggestions/`, so the
saved file applies with a plain `git apply`. A `-p0` fallback inside `verify` would have checked the patch
but saved a file that the agent's own `git apply` still rejects.

## Trade-offs and assumptions

- Prefix detection is all-or-nothing per diff. If a model mixes prefixed and unprefixed headers, the diff
  is left alone and may still be dropped. This is rare, and guessing per file risks stripping a real
  top-level `a/` directory.
- A repository whose top-level directory is literally `a/` or `b/`, with unprefixed headers, is read as
  already prefixed, the same way git reads it.
- `verify()` is not changed because open PR #112 rewrites that function. A direct caller that passes an
  unprefixed diff to `verify()` still gets `applies: False`. The only caller in the repository goes through
  `propose()`.

## Follow-ups

- Record `git apply --check`'s stderr in `checks` so dropped patches carry a reason (after #112 lands).
- Diffs that name only a file's base name (`--- torque.c`) still fail. The suggestion's own path could be
  used to repair them.
