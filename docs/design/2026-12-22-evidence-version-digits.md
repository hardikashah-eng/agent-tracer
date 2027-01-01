# Evidence pack: version pre-check reads only well-formed versions

Date: 2026-12-22 · Status: implemented · Code: `backend/evidence/pack.py` (`_version_errors`)

## Problem

`validate_pack` checks `schema_version` before the JSON Schema runs, so a pack written for a newer minor
(`0.7`) gets one clear error instead of a list of "unexpected property" errors. That pre-check split the
string on `.` and used `str.isdigit()` and `int()` on the minor part. `isdigit()` is true for many
non-ASCII characters, so:

| `schema_version` | Before | After |
|---|---|---|
| `0.²`, `0.①` | `int()` raises `ValueError`; `python -m backend.evidence validate` prints a traceback, exits 1 and skips every later pack | schema pattern error |
| `0.٢`, `0.２`, `0.02` | "pack is written for schema …; this agent-tracer reads up to 0.1", which hides every schema error and tells the user to upgrade | schema pattern error |
| `0.` + 5000 digits | `int()` hits Python's 4300-digit limit and raises | `0`s: pattern error; `9`s: reported as newer |

## Decision

Match the version against the schema's own pattern, `0\.(0|[1-9][0-9]*)`, with ASCII `[0-9]` and
`fullmatch`. Only a match can be "newer"; anything else falls through to the schema, which already
reports `does not match ^0\.(0|[1-9][0-9]*)$`. The minor is compared as (length, text): without leading
zeros that orders like the integer, with no `int()` call and no digit limit.

## Trade-offs and assumptions

- Assumes the schema's `schema_version` pattern stays canonical (no leading zeros). `_VERSION` sits next to
  the pins in `pack.py`; a schema change already has to touch that file to move `SCHEMA_SHA256`.
- `0.02` used to read as "newer"; it now fails the pattern. That is a behaviour change, but such a pack
  never validated under any schema.
- The CLI still catches only `PackError`. Other unexpected exceptions in validation would still crash it;
  this change removes the one reachable from pack content that was found.
