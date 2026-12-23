# Requirement IDs from a grouped `requirement_pattern`

Date: 2026-12-23 · Status: implemented · Scope: `backend/safety/extract.py` (`_context`)

## Problem

The safety manifest's `requirement_pattern` is a regular expression that finds
requirement IDs in a session's goal text and goal ID. `_context` collected them with
`pattern.findall(text)`. `findall` returns the whole match only when the pattern has
no capturing groups. A manifest author who writes the natural `\b(SWR|TSR)-\d+\b`
instead of the documented `\b(?:SWR|TSR)-\d+\b` gets:

- one group: the group text, so `"Implement SWR-12"` yields the ID `SWR`;
- two or more groups: tuples such as `('SWR', '12')`, and when the session also lists
  IDs in `requirements`, `sorted(set(ids))` raises `TypeError`, so
  `python -m backend.safety` exits with a traceback instead of a verdict.

The wrong ID then misses the requirements baseline, so ASIL escalation and the
requirement cross-checks run against `SWR` instead of `SWR-12`.

## Change

Collect `m.group(0)` from `pattern.finditer(text)`: the whole match is the ID,
whatever groups the pattern has. Patterns without groups behave exactly as before.

## Alternatives considered

- Reject grouped patterns in `load_manifest`. Rejects valid regexes for no gain, and
  `manifest.py` already has three open PRs (#61, #158, #159) editing it.
- Use group 1 when present. Guesses at intent; the whole match is what the docs and
  default pattern mean by "the ID".

## Trade-offs and assumptions

- Assumes the ID is the whole match. A pattern that relies on context outside the ID
  should use lookarounds (`(?<=req:)SWR-\d+`), which `group(0)` already excludes.
- An invalid regex or non-string `requirement_pattern` still fails at extract time,
  outside the CLI's `ValueError` handler; validating it belongs with #159's shape checks.
