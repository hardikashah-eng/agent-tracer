# Safety manifest: reject string patterns, normalise patterns

Date: 2026-12-23

## Problem

`load_manifest` (backend/safety/manifest.py) merged a user manifest over the
defaults and checked ASIL labels, but not the type of the list fields. The
classifier and rules iterate those fields, so a bare string was walked one
character at a time:

- `"paths": "src/brake/*"` (or `test_paths`): `_matches` tried each character
  as a glob. The `*` character matches every path, so **every file in the
  repository was classified at that component's ASIL** (a README became ASIL D,
  with ASIL D verification, coverage and review findings). A string without
  `*` matched nothing, so the component's own code fell back to QM silently.
- `"test_path_patterns": "tests/*"`: every path counted as a test file.
- `"required_verification": "unit_test"`: the rules demanded verifications
  named `u`, `n`, `i`, ... and blocked every session.
- `"approved_statuses": "approved"`: the baseline accepted single letters as
  statuses and no real status.

Separately, component patterns were not normalised while edit paths were
(`normalize_path` strips `./` and leading `/`, and turns `\` into `/`), so
`./src/brake/*` or `src\brake\*` never matched anything and the component's
edits were classified QM.

## Decision

Validate the shape at load and fail with an error that names the file (or
`manifest`), the component and the field, with a hint (`write ["src/brake/*"]`).
Normalise each path pattern with `normalize_path` at load, and drop empty
patterns so an all-empty list hits the existing "needs at least one path
pattern" error.

## Why reject instead of wrapping a string in a list

- The manifest is a configuration item in the safety case and its digest goes
  into every report. Silently reinterpreting it makes the recorded digest
  describe a manifest the tool did not literally read.
- The documented and example manifests always use lists.
- The sibling perf-manifest validation (PR #135) also rejects wrong shapes
  with a named field; the two loaders behave the same way.

Wrapping would be friendlier; it is a one-line change in `_strings` if the
project prefers it.

## Trade-offs

- A manifest that loaded before (with a string) now fails to load. That
  manifest was producing wrong classifications, so failing loudly is the safer
  outcome for a safety gate, but it can break a CI job that was "passing".
- Normalised patterns change `manifest_digest` for manifests that used `./`,
  leading `/` or `\` in patterns. Manifests with clean patterns keep the same
  digest.
- A leading `/` in a pattern is stripped, matching how edit paths are treated;
  a pattern written as an absolute host path now matches the same absolute
  edit path (with the leading `/` removed) instead of nothing.

## Not covered

- `requirement_pattern` type and regex validity, `coverage` value types,
  component `name` type and duplicate component names.
- Validation in `backend/perf/manifest.py` is handled by PR #135.
