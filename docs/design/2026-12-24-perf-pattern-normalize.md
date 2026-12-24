# Perf manifest: normalise path patterns before matching

Date: 2026-12-24 · Status: proposed · Area: `backend/perf/manifest.py`

## Problem

`backend.perf.manifest.matches` normalised the edit path (`normalize_path`: backslashes to `/`,
leading `./` and `/` removed) but compared it with the manifest patterns exactly as written.
A perf manifest that spells a pattern the way people often write paths matched nothing:

- `"paths": ["./src/brake"]` (or `"/src/brake/*"`, or `"src\\brake\\*"` from a Windows editor):
  an edit to `src/brake/torque.c` mapped to no task, so the predicted impact was 0, the HIL plan
  tier was `none` and `hil check` / `hil gate` said HIL was not required. The gate failed open.
- `"protected_paths": ["./perf/*"]`: an agent edit to `perf/budgets.json` raised no PERF-004
  blocker, so the evidence-integrity check missed the agent editing its own budgets.
- `"full_suite_paths": ["./src/brake/safety.c"]`: the forced full suite was not forced.

The ISO 26262 manifest has the same shape and open PR #159 normalises its patterns in
`load_manifest`; the perf manifest had no equivalent.

## Change

`matches` normalises each pattern with the same `normalize_path` it already applies to the
path, and skips patterns that are empty after normalisation. `tasks_for`, PERF-004 (protected
paths) and the forced full suite all go through `matches`, so all three are fixed in one place.

## Decisions

- **Normalise at match time, not in `load_perf_manifest`.** `load_perf_manifest` is rewritten by
  open PR #135 (field validation); changing it here would conflict. Normalising in `matches` also
  covers manifests passed as dicts that never went through the loader (`score_diff`, tests).
  Cost: a few string operations per pattern per edit, negligible next to diff parsing.
- **Empty patterns match nothing**, as before (`""`, `"./"` and `"/"` never matched a path).
- Patterns are not rewritten in the returned manifest, so reports still show what the user wrote.

## Trade-offs and limits

- A pattern that deliberately started with `./` to mean "literally a directory named `.`" is no
  longer expressible; no real repository path needs that, and edit paths could never carry it.
- Matching stays case-sensitive (`fnmatchcase`), unchanged.
- `is_target` (hardware globs) is not a path and is unchanged.
