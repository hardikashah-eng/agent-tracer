# Labelled silent-failure set and detector evaluation harness

## Problem

The runs that hurt most are the ones that look fine: status `completed`, no error event, a
confident answer, and the answer is wrong. The agent ignored or contradicted a tool result,
cited a document it never read, looped on the same call, read an error body as data, claimed
tests passed when they didn't, or broke an instruction that compaction dropped. Agent Tracer
has several per-session detectors (the Harness Advisor's eight, the diagnosis rules' five), but
none was built for silent failures, and nothing measures how well any of them finds one. Without
a labelled set, TRC-16's detectors would ship with no way to state precision or recall, and the
roadmap's "precision and recall published in docs" could not be met.

## Backlog item and goal

- **TRC-15 (P0)**, roadmap "Apr: Find silent failures": *Labelled set of 50 or more runs with
  silent failures.*
  - Verification: labels stored with the runs; schema check.
  - Validation: two reviewers agree on the labels (open: needs people).
- Unblocks **TRC-16** (detectors for ignored or contradicted tool results, fabricated citations,
  loops), whose validation is "precision and recall on the labelled set published in docs".
- Product goal: agent-tracer as the best tracing and analysis tool for developers. A tracer that
  can say "this completed run is probably wrong, here is the event" is the step past showing
  spans.

## Goals

- At least 50 labelled runs in the tracer's own event schema, covering the failure modes TRC-16
  names plus the common silent ones around them, with clean controls that look like failures.
- Each label carries its mode, the events that show it, a description and why it is silent.
- Synthetic, clearly marked data only; nothing from real users or real traces.
- A schema check that also proves each run is silent (no explicit failure signal anywhere).
- A deterministic harness that scores today's detectors per failure mode (precision, recall,
  localization) and takes new detectors as plain functions.
- A docs page with the label definitions and the current baseline, kept in sync by a test.

## Non-goals

- New detectors. Mapping existing ones to modes is in scope; writing the missing ones is TRC-16.
- Real or anonymized production traces, and an LLM judge.
- UI, API endpoints or storage in the SQLite labels table. The set is a file; it can be imported
  later through the existing ingest path because it uses the same event schema.
- Two-person label review (TRC-15's validation step).

## Design

`backend/silent_failures/`:

- `generate.py`: a small `Run` builder that emits real tracer events (`agent.start`,
  `context.snapshot` before each model call, `llm.before/after` with usage, `tool.before/after`
  with `success: true`, `agent.completed`) while keeping the prompt the model would see. Helpers
  model the failure mechanics directly: `tool(..., in_context=False)` for a harness that drops a
  result, `compact(drop=..., replace=...)` for compaction that removes or rewrites an
  instruction. One function per mode writes six runs; `clean()` writes six healthy runs and
  eight lookalikes. No randomness and a fixed time origin, so output is byte-stable.
- `silent-failures-v1.jsonl`: the generated set, one run per line, keys sorted. 56 runs: 7 modes
  x 6, plus 14 clean controls across 22 invented domains. Pinned by SHA-256 in `dataset.py` and
  in the test; marked `-text` in `.gitattributes`; added to package data so it ships in the wheel.
- `dataset.py`: mode definitions (one place, used by the docs and the label check), the loader
  (hash check for the bundled file, schema check always) and `validate_run`. The check enforces
  the label schema, that evidence seqs exist, that `silent_failure` agrees with the mode, that
  `lookalike` appears only on clean runs, that runs are synthetic, and that each run is silent:
  it ends `agent.completed`, status `completed`, and no event passes the advisor's own
  `is_failure` rule.
- `evaluate.py`: `Detector(name, claims, findings)` and `default_detectors()`, which wraps every
  per-session advisor detector and diagnosis rule and states the mode each claims
  (`ADVISOR_CLAIMS`, `DIAGNOSIS_CLAIMS`; unclaimed ones are reported as "unmapped" with their
  firing counts). `evaluate(runs, detectors)` computes per-detector and per-mode TP/FP/FN,
  precision, recall, `localized` (the finding's seqs hit the label's evidence), overall
  flagged-silent and flagged-clean counts, lookalike false alarms and uncovered modes.
  `to_markdown` renders the summary.
- `__main__.py`: `validate`, `evaluate [--json|--markdown]`, `build [--check] [-o]`. A separate
  entry point keeps `backend/cli.py` and the README untouched while several open PRs edit them.

Baseline today (see `docs/SILENT_FAILURES.md`): mapped detectors flag 12 of 42 silent failures
and 5 of 14 clean runs. Four modes have no detector: contradicted results, fabricated citations,
swallowed errors, premature success.

## Alternatives considered

- **Hand-written JSON fixtures.** Easier to read one run, but 56 hand-edited traces drift
  (wrong seqs, missing snapshots) and a label fix means editing JSON by hand. The generator
  keeps the mechanics in code and the file is still committed for anyone who wants to read it.
- **Generate at load time, commit nothing.** Smaller diff, but then the set is whatever the
  code says today; a pinned file makes any change to the data visible in review.
- **Store labels in the SQLite labels table** (`backend/labels.py`). That table is for
  people's labels on their own sessions; a shared benchmark belongs in the repo, versioned.
  The label fields line up so an import is straightforward later.
- **Score per event instead of per run.** More precise, but labels would need exact event spans
  for every mode and the existing detectors report findings at different granularities. Per-run
  scoring plus a `localized` count gets most of the value.
- **Use an LLM to write varied runs.** More realistic text, but not deterministic and not
  reviewable as code; it would also blur "synthetic" with "model output".

## Testing

`tests/test_silent_failures.py` (25 tests): pinned hash and byte-identical regeneration; size
and balance (at least 50 runs, at least 5 per mode, at least 10 clean, a lookalike per mode);
every run synthetic, silent and with valid evidence seqs; only `example.com` / `example.org`
hosts and addresses; ten mutations that `validate_run` must reject; duplicate and too-few
checks; hash drift refused and malformed JSONL named by line; deterministic evaluation; report
arithmetic; an oracle detector scores 1.0 everywhere and a fire-always detector gets the
expected precision; unknown claims refused; the docs baseline block equals the harness output;
CLI commands and exit codes.

Run: `AGENT_TRACER_DB=':memory:' python -m pytest -q tests/test_silent_failures.py` and
`ruff check --output-format=github .`.

## Risks

- **Synthetic runs are easier than real ones.** A detector tuned to this set can overfit its
  templates. Mitigation: lookalikes for every mode, varied wording, and the limits stated in the
  docs; real-trace validation stays a follow-up.
- **Generator bias.** The same author wrote the runs and the labels. Mitigation: `review` field
  says "not yet reviewed by people" until the two-reviewer step is done.
- **The docs test fails whenever a detector changes.** Intended: the published baseline must not
  go stale. The failure message says how to regenerate.
- **Small classes.** Six runs per mode; one run moves recall by about 0.17.

## Trade-offs and assumptions

- Assumed the event schema in `backend/advisor/model.py` and `backend/diagnosis.py` is the
  contract; runs are shaped so those modules read them without changes.
- Chose one label per run for clarity; where modes meet (a wrong claim about a test run), the
  docs give a precedence rule. Multi-label runs would score fairer on overlaps but complicate
  every metric.
- Mapped existing detectors to the closest mode. That makes efficiency-oriented detectors look
  weak at a job they weren't built for; the docs say so.
- The data file is about 270 KB because each model call carries a full prompt snapshot, which is
  what the context-provenance and instruction-removal rules need.
- Edits `pyproject.toml` package data (one line) and `.gitattributes`. Both were checked against
  the open PRs' branches for merge conflicts.

## Follow-ups

- TRC-16: detectors for the four uncovered modes, plus fixes for the documented blind spots
  (normalized-argument loops, in-place instruction rewrites, short ignored results), scored here.
- Two people review the labels; record agreement and flip `review` per run.
- Add runs drawn from real, consented, redacted traces as a separate set (`silent-failures-real`)
  so synthetic and real scores are reported side by side.
- Import the set into a local server for UI demos, and add a CI job that posts the baseline table.
