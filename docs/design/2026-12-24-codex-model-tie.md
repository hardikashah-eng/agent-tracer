# Codex session model is chosen the same way in every process

Date: 2026-12-24 · Status: proposed

## Problem

`backend/importers/codex.py` set the session's `metadata.model` with
`max(set(models), key=models.count)`. When two or more models have the same call
count, `max` returns the first of them in iteration order, and a `set` of strings
iterates in string-hash order. Python salts string hashes per process
(`PYTHONHASHSEED`), so importing the same tied log in two processes can store two
different models. Re-importing a log that grew, rebuilding the DB, or running the
CLI on another machine can flip the session model.

`metadata.model` feeds `backend/safety/extract.py` (`ctx.model`, ahead of the
first `llm.before` name), the overview text filter (`--query`), and anything that
reads the stored session metadata.

Reproduced on main with a two-turn log (one call on `model-b`, then one on
`model-a`): across `PYTHONHASHSEED=0..9` the stored model was `model-a` 4 times
and `model-b` 6 times.

## Change

`max(dict.fromkeys(models), key=models.count)`: the most-used model still wins;
a tie goes to the model seen first in the log. `dict.fromkeys` keeps insertion
order, so the result no longer depends on hashing.

## Trade-offs and assumptions

- "First seen" is a choice, not a spec. It matches the model the session started
  on, which is what a reader of the session list most likely expects. "Last
  seen" would be just as deterministic.
- Sessions already imported keep their stored model until their file changes or
  the DB is rebuilt (unchanged files are skipped by fingerprint).
- `backend/importers/claude_code.py` has the same expression. It is left alone
  here because open PRs edit that function; it should get the same one-line fix
  as a follow-up.

## Tests

`tests/test_codex_model_tie.py` (no FastAPI): two-way and three-way ties resolve
to the first-seen model; a strict majority still wins; the model is the same
across eight `PYTHONHASHSEED` values in subprocesses (fails on main under every
outer seed tried).
