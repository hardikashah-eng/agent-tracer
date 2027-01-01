# Match requirement IDs as whole tokens in REQ-005 and REQ-006

## Problem

The ISO 26262 rule pack decides whether a safety requirement is verified (REQ-005) and whether
changed code carries an `@implements` tag (REQ-006) by looking for the requirement ID in the lines
the agent added. Both checks used a plain substring test (`rid in line`). So for a change cited
against `SWR-1`:

- a test line `// @verifies SWR-14` (or `SWR-12`, `SWR-100`, `SWR-1a`) counted as a test linked
  to `SWR-1`, and an ASIL B/C/D session passed the gate with no test for its requirement;
- an `@implements SWR-12` tag in the source silenced the REQ-006 warning for `SWR-1`.

Projects number requirements sequentially, so `SWR-1` and `SWR-1x` sit side by side in most
baselines. This is a false pass in a safety gate, the worst failure direction for it.

## Change

`backend/safety/rules.py` gains `_cites(rid, line)`, which matches the ID only when it is not
preceded or followed by a word character (`(?<!\w)SWR\-1(?!\w)`). REQ-005's "test lines" check
and REQ-006's tag check use it. Nothing else changes: explicit `verification.result`
`requirements` lists were already compared by list membership, and the baseline `verified_by`
path is untouched.

## Tests

`tests/test_safety_requirement_id_match.py` (no FastAPI import, so it runs without the server
extras): `SWR-14`, `SWR-12`, `SWR-1a` and `XSWR-1` no longer link a test to `SWR-1`; exact
citations, including `[SWR-1]`, `SWR-1.` and a line naming both `SWR-1` and `SWR-14`, still do;
`@implements SWR-12` no longer satisfies REQ-006 for `SWR-1`. Five of the ten cases fail on main.

## Trade-offs and assumptions

- Token boundaries follow the manifest's default `requirement_pattern` (`\b...\d+\b`), so
  `SWR-1.2` still counts as citing `SWR-1`, the same way the pattern would extract `SWR-1` from
  it. A project that uses dotted sub-IDs and wants them kept apart needs a stricter rule.
- A preceding `-` is allowed (`PRJ-SWR-1` cites `SWR-1`), as `\b` would allow it.
- Sessions that passed before only because of a longer ID now fail with REQ-005 (blocker) or
  REQ-006 (warning). That is the intended correction, but a re-run of old sessions can flip
  their verdict.

## Follow-ups (not in this change)

- TRACE-002 compares normalised edit paths with un-normalised scope patterns, so a scope of
  `./src/brake/` flags every edit under `src/brake` as out of scope (false blocker).
