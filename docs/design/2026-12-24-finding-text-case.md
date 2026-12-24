# Keep hardware, build and verification names as reported in finding text

Date: 2026-12-24

## Problem

Two report messages ran their text through Python's `str.capitalize()`, which upper-cases the first
character **and lower-cases every other character**:

- `backend/perf/check.py`, PERF-003 ("HIL evidence rejected"): the observation joins the reasons a HIL
  run was rejected. A run on `RTX-4090` against target `Orin-X` with build `SHA-ABC123` read
  "Hardware rtx-4090 is not a target (orin-x); measured build sha-abc123 ...". The reviewer is told to
  rerun on a rig and build whose names no longer match what the harness, the rig inventory or the build
  system shows; case-sensitive build ids (and target globs, which `fnmatchcase` matches by case) make
  the lower-cased value actively wrong.
- `backend/safety/rules.py`, VERIF-001: the finding title is built from the verification type. Types are
  free strings (from `verification.result` events and the manifest's `required_verification`), so a
  safety plan requiring `MISRA_check` or `HIL_test` got titles "Misra check missing" / "Hil test missing".

## Change

Upper-case only the first character (`s[:1].upper() + s[1:]`) and leave the rest as reported. Default
types (`unit_test`, `static_analysis`) render exactly as before ("Unit test ...", "Static analysis ...").

## Alternatives considered

- A shared `sentence_case()` helper module: cleaner if more call sites appear, but adds a new module for
  two one-line uses. Not done; easy follow-up.
- Dropping capitalisation entirely: would change the first word of every PERF-003 message and the default
  VERIF-001 titles, breaking existing tests and report snapshots for no gain.

## Trade-offs

- The first character is still upper-cased, so a message whose first word is itself a case-sensitive id
  would have that one letter changed. Today both messages start with fixed English words or the
  verification type, so this does not occur for PERF-003 and only affects a lower-case first letter of a
  custom verification type (which is the intended sentence casing).
- `report_digest` values for sessions whose PERF-003 or VERIF-001 text contained upper-case ids change,
  because the text changes. Stored digests of old reports are not recomputed.
