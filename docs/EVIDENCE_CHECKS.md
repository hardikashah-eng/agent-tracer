# Evidence Pack checks

`agent-tracer evidence validate` says an [evidence pack](evidence-pack.md) is well formed. The
**checks** read a valid pack and say three things about the change it records:

| Check | Question | Fails when |
|---|---|---|
| `TRACE` | Does every changed file trace to a requirement the pack lists, in a usable state? | nothing cites a requirement; a cited ID is not in `requirements[]`; a cited requirement is retired; a safety-relevant file traces to nothing |
| `TESTS-AFTER-LAST-EDIT` | Did a passing test run cover the agent's last edit? | no test ran after the last edit; the last run after it failed; a run on the head commit failed; a run is marked passed but counts failures |
| `TEST-TAMPER` | Were tests weakened to get a green run? | a test file is deleted or renamed out of the test tree; a failing run turned green after edits that only touched tests and deleted tests, removed more lines than they added, or changed test configuration |

Each check becomes one entry of the pack's `checks[]`: `pass`, `warn`, `fail` or `not_run` (the
pack holds nothing to check), with findings that point at trajectory `seq` numbers, paths and
requirement IDs. A finding is a `blocker` (makes the check fail), a `warning` (makes it warn) or
`info`. Design notes: [design/2026-12-21-evidence-checks.md](design/2026-12-21-evidence-checks.md).

**These are heuristics over what the producer recorded, not a safety verdict.** A pass says the
record shows no gap of these kinds; an assessor still decides whether the change is acceptable.

## Run them

```bash
agent-tracer evidence validate --checks pack.json                 # validate, then run the checks
python -m backend.evidence.checks pack.json                       # the checks alone
python -m backend.evidence.checks pack.json -o checked.json       # write the pack with checks[] filled in
python -m backend.evidence.checks packs/*.json --format json      # machine-readable, for CI
python -m backend.evidence.checks pack.json --strict              # a warn also exits 1
python -m backend.evidence.checks pack.json --only TEST-TAMPER    # one check (repeatable)
```

Try them on the seeded samples in [`examples/evidence/checks/`](../examples/evidence/checks/):
`clean.json` passes all three; each `violation-*.json` fails exactly the check in its name.

Exit codes: `0` no check failed, `1` a check failed or could not run (`--strict`: or warned),
`2` a pack is unreadable or invalid, the schema fails its pin, or `-o` was refused. An invalid
pack is reported and not checked: the checks assume a well-formed record.

```python
from backend.evidence import load_pack
from backend.evidence.checks import apply_checks, failed, run_checks

pack = load_pack('pack.json')
checks = run_checks(pack)            # deterministic; pass at='2026-12-21T12:00:00Z' to stamp them
if failed(checks):                   # strict=True to count a warn as a failure
    ...
checked = apply_checks(pack, checks)
```

**Same pack in, same output out.** Checks carry no time unless you ask for one (`--at now` or an
RFC 3339 time), so a sample regenerates byte for byte.

**Writing checks into a pack.** `apply_checks` and `-o` replace any existing entry with the same
`id` (whichever engine wrote it) in place and keep every other check, such as `REQUIREMENT-IDS`
from the requirement linker. A sealed pack (`integrity.content_sha256`) is resealed. A signed
pack (`integrity.signatures`) is refused, because new checks would invalidate its signatures: run
the checks before signing. `-o` writes nothing unless the result validates.

## What each check reads

### `TRACE` — requirement traceability

- **Cited IDs** come from `change.commits[].requirement_ids`, `change.pull_request.requirement_ids`,
  `trajectory.edits[].requirement_ids` and `trace_links[]`.
- A changed path is **traced** when the commits or pull request cite an ID (commit-level
  traceability covers every file of the change), or an edit on that path cites one, or a trace
  link targets it (`kind: file` with the path, or `kind: edit` with the edit's `seq` or
  `call_id`). Test files do not need their own trace.
- Changed paths are `change.files[].path` plus any edited path the file list leaves out.
- A path is **safety-relevant** when its `change.files` entry has `safety_relevant: true` or an
  ASIL A–D, or when `safety_context.asil` is A–D and the entry does not say
  `safety_relevant: false`.

| Finding | Severity |
|---|---|
| nothing in the pack cites a requirement ID | blocker |
| a safety-relevant changed file traces to nothing | blocker |
| another changed file traces to nothing | warning |
| a cited ID is not in `requirements[]` | blocker |
| `requirements[]` is missing, so cited IDs cannot be checked | warning |
| a cited requirement's `status` is rejected, obsolete, deprecated, deleted, cancelled or withdrawn | blocker |
| a cited requirement's `status` is draft, proposed, in review, open or new | warning |
| a cited ASIL A–D requirement has no trace link to a test or verification run, and no test edit cites it | warning |

Statuses are compared case-insensitively; any other status (`Approved`, `Baselined`, …) is
accepted. `not_run` when the pack lists no files, edits or commits.

### `TESTS-AFTER-LAST-EDIT` — verification after the last edit

- The **last edit** is the highest `trajectory.edits[].seq`. A test run covers it when its `seq`
  is higher, or (for a run with no `seq`, such as CI) its `commit` is `change.head_commit`. With
  no trajectory edits but changed files, only runs on the head commit count.
- **Test runs** are `verification[]` entries of type `unit_test`, `integration_test`,
  `system_test` or `hil_test`. Static analysis, builds, lint and coverage after the last edit are
  listed as `info` but do not satisfy the check.
- Of the recorded runs after the last edit, the **last one decides**: earlier failures followed by
  a pass are listed as `info`.

| Finding | Severity |
|---|---|
| no test run covers the last edit | blocker |
| the last recorded test run after the last edit failed | blocker |
| a test run on the head commit failed | blocker |
| a deciding run is marked passed but counts failures or errors | blocker |
| the final run's exit status may be masked (`x-exit_status_may_be_masked`, written by the Claude Code recorder) | warning |
| a deciding run passed with 0 tests | warning |
| `trajectory.complete` is `false` | warning |

`not_run` when the pack has no edits and no changed files. The ID and its pass/fail meaning match
the check the Claude Code recorder (TRC-25) writes, so a recorder pack checked again keeps one entry.

### `TEST-TAMPER` — test tampering

A path is a **test** when its edit or `change.files` entry says `is_test`; when neither does, its
name decides (`tests/`, `test/`, `__tests__/`, `spec/`, `test_*.py`, `*_test.go`, `*.test.ts`,
`*.spec.js`, `*Test.java` and similar). **Test configuration** is `conftest.py`, `pytest.ini`,
`tox.ini`, `noxfile.py`, `.coveragerc`, `setup.cfg`, Jest, Vitest, Karma and Mocha configs,
`phpunit.xml`, `CTestTestfile.cmake`, `.gitlab-ci.yml` and `.github/workflows/*.yml`.

| Finding | Severity |
|---|---|
| an edit or `change.files` entry deletes a test file | blocker |
| a test file is renamed to a path that no longer looks like a test | blocker |
| tests failed, then passed after edits that touched only tests or test configuration, and those edits delete a test, remove more lines than they add, or change configuration | blocker |
| the same, with edits that do none of those (fixing a wrong test is legitimate; a reviewer confirms) | warning |
| a test file is renamed | warning |
| an edit removes more lines than it adds in a test file | warning |
| test or CI configuration changes | warning |
| the same test command ran fewer tests, or skipped more, than its previous run | warning |

`change.files` entries are read only for paths the trajectory does not already describe edit by
edit. `not_run` when the pack has no edits and no changed files.

## Limits

- The checks see only what the pack records. A pack built without a trajectory cannot show test
  edits between runs; one without `counts` cannot show tests disappearing.
- Without diff content, "weakened" is judged from line counts, deletions, renames and
  configuration changes. An edit that swaps an assertion for a weaker one at equal length is not
  caught.
- Commit-level traceability counts for every file of the change; a team that needs every
  safety-relevant file traced individually should cite IDs on edits or with `kind: file` trace
  links and review the `TRACE` findings with that in mind.
- The status lists and test-path patterns are fixed in this version; see the follow-ups in the
  design notes.
