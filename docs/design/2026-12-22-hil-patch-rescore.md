# Re-score LLM HIL patches on the same terms as their suggestion

Date: 2026-12-22. Status: proposed.

## Problem

`hil suggest --llm` keeps a model-written patch only if the patched change scores lower than the
current change. `backend.hil.patcher.verify` compared two numbers that measure different things:

- `score_before` is one task's score from `suggest_for_diff`, computed with the functions that enclose
  each added line (`core.enclosing_functions`), so the profile's hotness applies.
- `score_after` was the whole change's maximum across tasks, from `score_diff` with no enclosing
  functions. When a hunk starts at the top of a file, git's hunk header names no function, so hotness
  falls back to `UNKNOWN_HOT_FACTOR` (0.65).

Two wrong outcomes followed, both reproduced on main:

1. A comment-only patch for a hot task "lowered" the score from 0.825 to 0.536 and, with no `verify`
   command in `.hil.json`, was written to `.hil/suggestions/` as a verified patch.
2. A patch that removed the only flagged line in a lower-scored task (0.275) was dropped, because the
   other task's score (0.536) was not lower than 0.275.

## Change

- `verify()` takes an optional `task`. It finds enclosing functions in the throwaway worktree
  (`enclosing_functions(Project(root=wt, ...), diff)`) and passes them to `score_diff`.
- The new `task_score(impact, task)` returns that task's score, or 0.0 once no edit touches the
  task; with `task=None` it returns the whole change's score, as before.
- `core.suggest` passes `task=s['task']`.

## Trade-offs and assumptions

- `task` is a keyword with a default, so other callers keep the whole-change comparison. They still get
  the enclosing-function fix, which changes their `score_after` when hunk headers lacked function names.
- A patch that clears its task scores 0.0 even if it adds a flag in another task. That is consistent
  with `score_before` being per task, and the verify command (build and tests) still runs. Guarding
  other tasks against regression is a separate rule and is left for a follow-up.
- Enclosing functions are read from the worktree files, which hold the patched content. This is the
  same scan the suggestion used on the project's working tree.
