# Claude Code session model is chosen the same way in every process

Date: 2026-12-24 · Status: proposed · Area: `backend/importers/claude_code.py`

## Problem

The Claude Code importer set the session's `metadata.model` with
`max(set(models), key=models.count)`. When two or more models have the same number of
calls, `max` returns the first of them in iteration order. A `set` of strings iterates in
string-hash order, and Python salts string hashes per process (`PYTHONHASHSEED`). So the
same tied transcript can be stored with a different model each time it is imported:
after the log grows, after the database is rebuilt, or on another machine.

Reproduced on main with a transcript of one response on `model-b`, then one on
`model-a`: across `PYTHONHASHSEED=0..9` the stored model was `model-a` 4 times and
`model-b` 6 times.

`metadata.model` is what users see for the run: it is the fallback for `ctx.model` in
the ISO 26262 safety report's `configuration.model` (`backend/safety/extract.py`), and the
overview's text filter matches it.

The Codex importer has the same expression; open PR #193 fixes that one and names this
file as the follow-up.

## Change

`max(dict.fromkeys(models), key=models.count)`: the most-used model still wins, and a tie
goes to the model seen first in the transcript. `dict.fromkeys` keeps insertion order, so
the result no longer depends on hashing. Same expression and tie rule as #193.

## Trade-offs and assumptions

- "First seen" is a choice, not a spec. It is the model the session started on, which is
  what a reader of the session list most likely expects, and it matches #193 so both
  importers agree. "Last seen" would be just as deterministic.
- Sessions already imported keep their stored model until their file changes or the DB is
  rebuilt (unchanged files are skipped by fingerprint).
- `models` holds one entry per assistant `message.id`, so a response split across several
  transcript lines still counts once. That is unchanged.

## Tests

`tests/test_claude_code_model_tie.py` (no FastAPI): two-way and three-way ties resolve to
the first-seen model, a strict majority still wins, and the model is the same across
eight `PYTHONHASHSEED` values in subprocesses (that test fails on main under every outer
seed; the in-process tie tests fail on main for some seeds).
