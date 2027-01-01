# Walkthrough for the ISO 26262 and HIL packs, with doc commands checked in CI

Date: 2026-12-21
Backlog item: TRC-22 "Docs for the ISO 26262 and HIL packs" (P2, Jun: 2.0 GA).
Verification in the backlog: doc commands run in CI. Validation: a safety
engineer follows the docs to a sample report.

## Problem

The ISO 26262 rule pack and the HIL performance gates are documented as
reference pages ([ISO26262_RULE_PACK.md](../ISO26262_RULE_PACK.md),
[HIL_PERF_GATES.md](../HIL_PERF_GATES.md), [HIL_AGENT_LOOP.md](../HIL_AGENT_LOOP.md)).
They explain every rule, but there is no path a newcomer can follow from a
clone to a report, and nothing checks that the commands in the docs still work:

- The quick starts mix runnable commands with placeholders (`--manifest
  safety.json`, `--db data/...`) that fail when pasted.
- The demos write into the checkout (`examples/*/sessions`, `docs/samples/*.md`),
  so trying them dirties the repository and can overwrite the committed samples.
- The HIL agent loop and its hooks have no worked example a reader can run
  without a farm, although a mock farm exists.
- Output quoted in docs drifts silently when a rule or report format changes.

## Goal

Fits the repository goal (the best tracing and analysis tool for developers, on
a laptop or in the cloud) by making the two most domain-specific analysis packs
adoptable by the people who sign off on them: a functional-safety or validation
engineer should reach a report, a CI gate decision, a refused edit and a HIL
gate in about 15 minutes on a laptop, with no services and no installs beyond
Python, bash and git.

### Goals

- One walkthrough, `docs/SAFETY_HIL_WALKTHROUGH.md`, covering both packs end to
  end on synthetic data: gate all sessions, read a finding, gate one change and
  keep the JSON evidence record, pending-review policy, Jira baseline, pre-edit
  hook, PERF gate, HIL scope prediction, and the `hil` loop plus push hook on
  the mock farm.
- Every command in it runs in CI with its expected exit code and quoted output.
- Nothing in the walkthrough writes into the checkout.

### Non-goals

- Rewriting the reference pages or the README (the README is being edited by
  several open PRs).
- A new CI workflow: the doc check runs as a normal pytest test, so the existing
  `tests.yml` job runs it on Python 3.10 and 3.13.
- Checking every fenced block in every doc. Only blocks marked for checking run.
- Live Jira or real HIL farm steps; those need credentials and hardware.
- Safety-case content beyond what the rules already cite.

## Design

### Walkthrough

`docs/SAFETY_HIL_WALKTHROUGH.md` is written for a safety engineer, in steps that
each say what to run, what it shows and why it matters for an assessor. It works
in a scratch directory with the checkout on `PYTHONPATH`. It ends with a table
of where each output fits in a safety case, using only the clauses the rules
already cite, and the steps to move to a real project. The three reference
pages link to it.

### `--out DIR` for the demos

`examples/safety_demo.py` and `examples/perf_demo.py` gain `--out DIR`. With it,
the manifest, requirements, Jira export, profile, sessions and the report go
under `DIR`; the checkout is not touched. Without it, behaviour is byte-for-byte
unchanged (checked by re-running both demos and seeing no diff in the
committed samples). A test checks that `--out` produces the same reports as the
committed `docs/samples/*.md`, so the walkthrough and the samples agree.

### Doc check: `tools/doc_check.py`

A small, standard-library runner:

- **Opt-in markers.** A fenced `bash`/`sh` block runs only if the line directly
  above it is `<!-- doc-check: ... -->`. HTML comments are invisible on GitHub,
  so readers see plain commands. Options: `exit=N` (default 0) and repeatable
  `expect="text"` (substring of stdout or stderr). Malformed markers (unknown
  option, marker not on a shell fence, unclosed fence) are errors, not skips,
  so a typo cannot silently turn a check off.
- **Execution model.** Blocks run in order, each as one `bash -e -o pipefail`
  script, sharing one working directory (like a reader's terminal) but not
  environment variables. A failing command in the middle of a block fails it,
  so a block that expects a non-zero exit keeps that command last.
- **Pinned environment.** Repository root on `PYTHONPATH`; `python` and
  `python3` shims to the interpreter running the check; `GIT_CONFIG_GLOBAL` and
  `GIT_CONFIG_NOSYSTEM` so a developer's git config (for example commit
  signing) cannot change the result; `AGENT_TRACER_*`, `AGENT_SAFETY_*` and
  `AGENT_HIL_*` variables from the caller dropped.
- **Links.** Relative Markdown links outside code blocks must resolve.
- **CLI.** `python tools/doc_check.py DOC... [--workdir DIR] [--list]`; exit 0
  all good, 1 a block or link failed (with the block's output), 2 malformed doc
  or no bash. Without `--workdir` it uses and removes a temporary directory.

`tests/test_doc_check.py` unit-tests the parser and runner and runs the whole
walkthrough in `tmp_path`, asserting every block passes, the walkthrough shows
all three exit codes (0, 1, 2), and the committed samples and example inputs
are unchanged afterwards.

## Alternatives considered

- **Run every `bash` block in every doc.** Many existing blocks are
  illustrative (placeholders, real farms, servers). Opt-in markers let docs be
  checked one at a time.
- **mdsh / cram / pytest-markdown plugins.** They would add a dependency (no
  installs in this change) and most check exact output; exact output makes
  docs brittle, while substring `expect` pins only the facts the prose states.
- **Doctest-style Python examples.** The audience runs CLIs in CI, not Python;
  the doc should show what they will type.
- **A separate CI job or workflow.** Would touch `tests.yml` or add a workflow
  that open PRs also edit; a pytest test runs in the existing job with no
  workflow change.
- **Keep demos writing into the repo and run the walkthrough from the
  checkout.** Simpler, but tests would rewrite tracked files and readers would
  get a dirty tree. `--out` is a small, backwards-compatible change.

## Testing

- `AGENT_TRACER_DB=':memory:' python3 -m pytest -q tests/test_doc_check.py`: 16 passed.
- `python3 tools/doc_check.py docs/SAFETY_HIL_WALKTHROUGH.md`: 22/22 blocks passed.
- Full suite compared with main: the same 1 failure and 19 collection errors as
  main (FastAPI and pytest-asyncio are not installed here); 16 more passes.
- `ruff check --output-format=github .`: clean.
- The runner caught a real mismatch while writing the doc (a `grep -A12`
  window too short to show PERF-004), which is the failure mode it exists for.

## Risks

- **Runtime.** The walkthrough runs about 20 short CLI calls; about 5 seconds
  locally. A per-block timeout (120 s) bounds a hang.
- **Platform.** Needs bash and git. Tests skip without them, so a Windows run
  without Git Bash skips the doc check rather than failing. CI is Ubuntu.
- **Output drift fails CI.** Intended: if a rule's wording or a digest changes,
  the walkthrough must be updated in the same PR. Expectations are substrings,
  and digests are checked to 16 hex characters, to keep that churn small.
- **`hil` on a nested git repository.** The walkthrough makes a git project in
  the scratch directory. If a reader runs it inside another repository, the new
  repository is nested, which is harmless.
- **Shell execution.** The runner executes commands from a Markdown file. It is
  meant for this repository's own docs in CI; it is not a sandbox and should
  not be pointed at untrusted docs.

## Trade-offs and assumptions

- Assumed the audience has Python 3.10+, bash and git; the packs use only the
  standard library, so no `pip install` step is shown.
- Chose substring expectations over exact output: less brittle, but a change
  that keeps the quoted text and breaks something else would still pass.
- Chose `python3` in the doc (works on macOS and Linux); the runner shims both
  names to one interpreter.
- Chose to fail on unknown marker options rather than ignore them (safer
  default, easy to relax).
- The safety-case table maps outputs only to the clauses the rules cite; the
  digests and PERF rows say "none" rather than invent a clause. A safety
  engineer still has to review it (backlog validation).
- Default demo behaviour is unchanged so existing docs and samples stay valid.

## Follow-ups

- Mark and check the quick-start blocks in `ISO26262_RULE_PACK.md` and
  `HIL_PERF_GATES.md` once their placeholder commands are replaced with
  runnable ones (the `--db` example needs a sample database).
- `python -m backend.safety.requirements` prints a `RuntimeWarning` from runpy
  because `backend.safety` imports the module first; move the CLI to
  `backend/safety/__main__` subcommands or import lazily.
- Extend the walkthrough with the Evidence Pack once TRC-25 to TRC-28 merge.
- Add `doc_check` coverage for `GETTING_STARTED.md` (TRC-06) after the open PR
  that edits it lands.
- Backlog validation: have a functional-safety engineer follow the walkthrough
  and review the safety-case table.
