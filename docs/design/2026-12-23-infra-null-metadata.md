# Infrastructure cohorts: treat null metadata as unknown

Date: 2026-12-23
Status: implemented

## Problem

`backend/infrastructure.py` decides whether a run recorded a dimension
(`node_id`, `binary_version`, `bsp_version`, `scenario_id`, `model_version`)
in three places, and they disagreed:

- Cohort values skip a key whose value is `None` (`metadata.get(field) is not None`).
- `missing_metadata_runs` used `k in s.metadata`, so a run whose metadata was
  `{"node_id": null, ...}` counted as having metadata, though it joins no cohort.
- `matched_dimensions` used `str(metadata.get(key, 'unknown'))`, so a null showed
  as the string `'None'` instead of `'unknown'`.
- `experiment_plan` marked a pair `controlled` when every key was present, even
  if both sides were `null` for the dimensions it claims are matched.

JSON clients send `null` for "not known", so the API reported unknown
dimensions as matched and under-counted runs missing metadata.

## Decision

A key whose value is `None` means the same as a missing key in all three
places. A small `label(metadata, key)` helper gives `'unknown'` for both.
Falsy recorded values (`0`, `''`, `False`) still count as recorded.

## Trade-offs and assumptions

- Assumes no client uses `null` to mean a real, recorded value. Cohorts already
  assumed this, so the change makes the module agree with itself.
- `controlled` becomes stricter: pairs with null dimensions now read `False`.
  That is the safe direction for a claim about matched experiments.
- The helper sits at the end of the file to keep this change apart from open
  PR #71, which edits the top of `correlate`.

## Not changed

- Cohort membership compares `str(value)`, so `1` and `'1'` share a cohort and
  a recorded string `'None'` would also pick up null runs. Left as is.
