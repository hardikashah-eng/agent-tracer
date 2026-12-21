# TRACE-002 scope normalisation and TAMPER-004 rerun detection

Date: 2026-12-21. Scope: `backend/safety/rules.py`, new `tests/test_safety_scope_and_rerun.py`.

## Problem

1. **TRACE-002 false blocker.** `classify_path` normalises every edit path (`./` and a
   leading `/` stripped, `\` turned into `/`), but the session `scope` patterns were
   matched raw. A scope of `["./src/brake/"]` or `["/src/brake"]` matched nothing, so
   every in-scope edit was reported out of scope and an ASIL B change failed the gate.
2. **TAMPER-004 missed reruns.** The rule pack documents TAMPER-004 as "a verification
   failed then passed with no edit in between". The code compared only adjacent
   verifications, so `unit_test` fail → `static_analysis` → same `unit_test` pass, with no
   edit, was never flagged.

## Change

1. Normalise each scope pattern with the existing `manifest.normalize_path` before
   matching, the same function that normalises edit paths.
2. Track the previous run per verification key (`(type, command or tool)`) and compare each
   run with that, instead of with the previous run of any kind. A fail → fail → pass streak
   still yields one finding, as before.

## Trade-offs and assumptions

- A scope pattern that really starts with `/` meaning "filesystem root" is treated as
  repo-relative. Edit paths already get that treatment, so this only makes the two agree.
- TAMPER-004 now fires on more sessions. It is a warning, so it changes the verdict only in
  strict mode. An agent that legitimately reruns a flaky test after other checks will now be
  asked about it; that is the documented intent.
- "Same verification" keeps the existing key (`type` plus command or tool). Two different
  commands of the same type are still treated as different verifications.

## Not changed

- `fnmatch` semantics (`*` crosses `/`) and the directory-prefix fallback are unchanged.
- Other rules, the manifest format and the report shape are unchanged.
