# Evidence Pack checks: traceability, tests after the last edit, test tampering

## Problem

Schema v0 (TRC-24, on main) gives every AI-assisted change one JSON record, and `validate` says
whether that record is well formed. Nothing yet reads a valid pack and answers the three
questions a reviewer or functional safety engineer asks first: does the change trace to an
approved requirement, was it tested after the agent's last edit, and did the agent weaken tests
to get a green run? Without that, the pack is a filing format, and the planned merge gate
(TRC-29) has nothing to gate on.

## Backlog item and goal

- **TRC-27 (P0)**, roadmap "Feb: Evidence Pack MVP": *Evidence Pack: run the three checks
  (traceability, verification after last edit, test tampering) on the schema.*
  - Verification: each seeded violation fails exactly one check.
  - Validation: a safety engineer agrees with the passes and failures on the sample repo.
- The sheet lists TRC-25 (Claude Code recorder, open PR #35) and TRC-26 (requirement links, open
  PR #36) as dependencies. They produce data; the checks only read fields that schema v0 already
  defines, so the item stands alone on main and is tested with hand-built packs. When #35 and #36
  merge, their packs are checked with no change here.
- Product goal: agent-tracer as the best tracing and analysis tool for developers, on laptops or
  in the cloud. The checks turn a recorded agent session into a verdict a developer can act on
  before review, offline, in milliseconds.

## Goals

- Three deterministic checks over a schema v0 pack, each producing a `checks[]` entry whose
  findings point at `seq` numbers, paths and requirement IDs.
- Seeded sample packs: one clean, and one per check that fails only that check.
- A library API (`run_checks`, `apply_checks`, `failed`), a standalone CLI, and
  `agent-tracer evidence validate --checks`.
- Exit codes a CI job or the TRC-29 GitHub Action can gate on.
- No network, no repository access, no new dependency, no schema change.

## Non-goals

- Producing packs (TRC-25, TRC-26), signing or chaining them (TRC-28), or the merge gate (TRC-29).
- Reading diffs, the repository or CI to find more than the pack records.
- Certifying anything. A pass is "no gap of these kinds in the record", not "safe".
- Configurable rule sets (status lists, test patterns, severities): fixed in v0.1.

## Design

`backend/evidence/checks.py` holds the three checks. Each takes a pack and returns one check
dict (`id`, `name`, `status`, `engine`, `engine_version`, `summary`, optional `at`,
`findings[]`). A finding is a `blocker`, `warning` or `info`; the status is `fail` with any
blocker, `warn` with any warning, else `pass`, and `not_run` when the pack has nothing to check.

| ID | Reads | Core rule |
|---|---|---|
| `TRACE` | commit, PR and edit `requirement_ids`, `trace_links`, `requirements`, `change.files` safety flags, `safety_context.asil` | every non-test changed path traces to an ID (commit-level counts for all paths), every cited ID is in `requirements[]` and not retired, ASIL A–D requirements link to a test |
| `TESTS-AFTER-LAST-EDIT` | `trajectory.edits`, `verification`, `change.head_commit`, `trajectory.complete` | a test run with a higher `seq` than the last edit, or a run on the head commit, passed; the last such recorded run decides |
| `TEST-TAMPER` | edits (operation, line counts, `is_test`), `change.files`, recorded test runs and their `counts` | no deleted or renamed-away tests; a red run is not turned green by test-only edits that delete, shrink or reconfigure tests; the same command does not run fewer tests or skip more |

The rules and severities are listed in [EVIDENCE_CHECKS.md](../EVIDENCE_CHECKS.md).

Choices:

- **IDs.** `TRACE` and `TEST-TAMPER` match the `full.json` sample on main.
  `TESTS-AFTER-LAST-EDIT` matches the check the Claude Code recorder (#35) writes, with the same
  pass/fail meaning, rather than the sample's `VERIF-AFTER-EDIT`, so a recorder pack that is
  checked again has one entry for it, not two names for the same question.
- **Validate first.** The CLIs check only packs that validate; an invalid pack is reported and
  exits 2. The functions are still written defensively, and a check that raises becomes
  `status: error` (counted as failed), never a pass.
- **Deterministic by default.** No `at` unless asked (`--at now` or a time), findings in a stable
  order, at most 100 per check. TRC-30 needs a sample that regenerates identically.
- **Applying checks.** `apply_checks` replaces same-ID entries in place, keeps other checks (for
  example `REQUIREMENT-IDS` from #36), reseals a sealed pack, and refuses a signed one because new
  checks would invalidate its signatures. `-o` writes only a pack that still validates.
- **CLI wiring.** `validate --checks` touches only `_validate` and one `add_argument` line in
  `backend/evidence/__main__.py`, because open PRs #35 and #36 both rewrite the subcommand table
  and `main()`. The full option set (`--strict`, `--only`, `-o`, `--at`) lives in
  `python -m backend.evidence.checks`.

```mermaid
flowchart LR
    pack[("evidence pack")] --> validate["validate_pack<br/>schema + consistency"]
    validate -- invalid --> report2["reported, exit 2"]
    validate -- valid --> run["run_checks"]
    run --> trace["TRACE"]
    run --> tests["TESTS-AFTER-LAST-EDIT"]
    run --> tamper["TEST-TAMPER"]
    trace & tests & tamper --> out["checks[] entries<br/>findings → seq, paths, IDs"]
    out --> cli["text / JSON, exit 0 / 1"]
    out --> apply["apply_checks → checked pack<br/>(resealed; signed refused)"]
```

## Alternatives

- **One `check` subcommand in `backend/evidence/__main__.py`.** The obvious UX, but it edits the
  same lines as #35 and #36 and would conflict with both. `validate --checks` plus the module CLI
  gives the same function now; a `check` alias is a two-line follow-up once those merge.
- **Run checks inside `validate` always.** Mixes "is the record well formed" with "is the change
  acceptable", and would turn every existing `validate` call red on packs that are valid but
  untested.
- **Diff-based tamper detection** (assertions removed, `skip` markers added). Stronger, but the
  pack carries hashes, not hunks, unless built with content. Line counts, deletions, renames,
  configuration changes and test counts work on every pack; content-aware rules are a follow-up.
- **Judge with an LLM.** Not deterministic, costs tokens, and an assessor cannot re-run it.
- **Key replaced checks by `(id, engine)`.** Would leave two `TRACE` entries from two engines;
  a reader expects one verdict per ID.

## Testing

`tests/test_evidence_checks.py` (59 tests, no FastAPI needed):

- The item's verification: the clean sample passes all three checks and each seeded
  `violation-*.json` fails exactly its own check; every sample stays valid with checks applied;
  `full.json` passes and `minimal.json` is `not_run`.
- Determinism, no input mutation, `at` stamping and its validation, a crashing check reported as
  `error`, `--only`, finding cap.
- `TRACE`: no ID anywhere, unknown ID, missing `requirements[]`, retired and draft statuses,
  ASIL requirement without a test link, safety vs non-safety untraced files, `safety_context.asil`,
  file and edit trace links (by `seq` and `call_id`), test files exempt.
- `TESTS-AFTER-LAST-EDIT`: no test, failing final run, red then green, CI on the head commit
  (passing, other commit, failing), earlier runs ignored, masked exit status, passed-with-failures,
  zero tests, incomplete trajectory, no trajectory, test types only.
- `TEST-TAMPER`: deletes, path heuristics vs explicit `is_test`, renames, shrinking edits, test
  and CI configuration, `change.files` without a trajectory, green by test-only edits (with and
  without weakening), a source fix in between, fewer tests and more skips per command.
- `apply_checks`: in-place replacement, other engines kept, idempotent, resealing, signed refused.
- CLI: exit codes 0/1/2, `--strict`, `--only`, `--format json`, `-o`, `--at now`, refusals;
  `validate --checks` and `agent-tracer evidence validate --checks`.

## Risks

- **False confidence.** A pass can be read as "safe". The docs and summaries say what was and was
  not checked, and the schema doc already marks checks as claims for an assessor to confirm.
- **False alarms.** Test-path heuristics or a legitimate test fix can warn; explicit `is_test`
  from the producer overrides the heuristic, and test-only fixes without weakening are warnings,
  not blockers.
- **Drift with the recorder's own `TESTS-AFTER-LAST-EDIT`.** Same ID and meaning today; if #35
  changes its rule, the later writer wins on `apply_checks`. A follow-up can have the builder call
  this module instead of its own copy.

## Trade-offs and assumptions

- Commit- or PR-level requirement IDs trace every file of the change. Stricter per-file tracing
  would flag most real repos; teams that need it can read the per-file findings when they cite
  IDs on edits.
- Unknown requirement IDs are blockers only when `requirements[]` is present; without it the check
  warns, because a pack from a repo with no requirement export should not fail on that alone.
- Without a trajectory, only a run on `change.head_commit` shows the final code was tested; such a
  pack with no head-commit run fails `TESTS-AFTER-LAST-EDIT`.
- The last recorded test run after the last edit decides; a failing run on the head commit fails
  the check even when a recorded run passed.
- Assumed status vocabularies (retired: rejected, obsolete, deprecated, deleted, cancelled,
  withdrawn; unsettled: draft, proposed, in review, open, new) and test-path patterns are common
  defaults, not tied to one requirements tool.
- `full.json` keeps its illustrative `VERIF-AFTER-EDIT` entry from `example-checker`; it is not
  renamed here to leave the sample and its digest unchanged.

## Follow-ups

- `agent-tracer evidence check` subcommand once #35 and #36 merge (and have the #35 builder call
  `check_tests_after_last_edit`).
- Content-aware tamper rules when hunks are in the pack: removed assertions, added skip or xfail
  markers, loosened tolerances.
- Per-repo configuration: status vocabularies, test and config patterns, severities, per-file
  tracing for safety-relevant paths.
- TRC-28 signs packs after checks; TRC-29 gates merges on the exit code; TRC-30 runs the checks
  on the open-source sample repo for the safety engineer's review (the item's validation).
