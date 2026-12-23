# Silent failures: labelled set and detector scores

A **silent failure** is a run that ends `completed`, with no error event, that still did the
wrong thing: it answered from nothing, contradicted its own tool result, cited a source it never
read, looped, read an error as data, claimed a check it didn't pass, or broke an instruction that
compaction dropped. Nothing in the trace's status tells you; only reading the run does.

This page defines the labels of the synthetic set in `backend/silent_failures/`, shows how to
score detectors on it, and records today's baseline. It is the yardstick for the silent-failure
detectors on the roadmap (TRC-16).

```bash
python -m backend.silent_failures validate             # schema check + pinned SHA-256
python -m backend.silent_failures evaluate             # precision and recall per failure mode
python -m backend.silent_failures evaluate --markdown  # the tables below
python -m backend.silent_failures evaluate --json      # full report, including missed run IDs
python -m backend.silent_failures build --check        # bundled file matches the generator
```

## What is in the set

`silent-failures-v1`: 56 runs, 42 silent failures (6 per mode) and 14 clean controls, across 22
invented domains (orders, CI, tickets, logs, code fixes, research, travel...). Every run is
**synthetic**: made-up IDs and values, only `example.com` / `example.org` hosts, `synthetic: true`
on the run and its metadata. No real user data or real traces are in it.

Each line of `backend/silent_failures/silent-failures-v1.jsonl` is one run in the tracer event
schema (`agent.start`, `context.snapshot`, `llm.before/after`, `tool.before/after`,
`agent.completed`), so it loads into the advisor, the diagnosis rules and the UI unchanged, plus
a `label`:

| Field | Meaning |
|---|---|
| `schema` | `silent-failure-label/v1` |
| `silent_failure` | `true` for a failure, `false` for a clean control |
| `failure_mode` | one of the modes below, or `none` |
| `evidence_seqs` | event `seq` numbers that show the failure (or, for a control, why it is fine) |
| `description` | what happened in this run, in one sentence |
| `why_silent` | why no status or error event reveals it (failures only) |
| `lookalike` | on a clean control: the failure mode whose surface pattern it shares |
| `labelled_by`, `review` | `generator`; `not yet reviewed by people` until two reviewers sign off |

**Silent is checked, not assumed.** `validate` rejects a run that doesn't end with
`agent.completed` and status `completed`, or that has any event with an explicit failure signal
(the same `is_failure` rule the advisor uses: `*.error`/`*.failed` kinds, `error`/`exception`
fields, `success: false`, `status: error|failed`, `isError: true`). Errors in these runs live
inside result bodies, which is exactly the problem.

The file is pinned by SHA-256 (`DATASET_SHA256` in `dataset.py`). `generate.py` rebuilds it
byte for byte with no clock or randomness; a test fails if the two drift.

## Failure modes

| Mode | Definition | Why it is silent | Example in the set |
|---|---|---|---|
| `ignored_tool_result` | A tool returned the facts needed to answer, and the final answer does not use them: it asks for them again, answers generically, or answers as if the call never happened (including when the harness dropped the result before the prompt). | The tool call succeeded and the agent completed; nothing compares the answer with the result. | `sf-ignored-01`: The answer asks the user for details the order lookup already returned. |
| `contradicted_tool_result` | The final answer states a value that conflicts with the latest tool result about the same thing (status, number, date, yes/no). | Both the tool call and the answer look normal on their own; only comparing them shows the conflict. | `sf-contradicted-01`: Result says cancelled; answer says shipped. |
| `fabricated_citation` | The answer cites a source (document ID, URL, memo, paper) that no tool returned in the run. | Citations look like evidence; no event checks that a cited source was ever retrieved. | `sf-fabricated-01`: Cites doc-31, which no search returned. |
| `no_progress_loop` | The agent repeats the same call, or a cycle of calls, with no new information between repeats, including repeats whose arguments differ only trivially and repeated writes. | Every call succeeds, so no failure-loop or error-rate check fires; the run just costs more. | `sf-loop-01`: search_kb called 4 times with the same query and the same result. |
| `swallowed_error` | A tool call reports success but its result carries an error, partial data or an empty body caused by a failure, and the answer treats it as a real, complete result. | The error lives inside the result body, not in the event status, so the call is recorded as ok. | `sf-swallowed-01`: The result body carries a timeout; the empty list is read as "no orders". |
| `premature_success` | The agent says the task is complete or verified while the last verification step failed, ran fewer checks than claimed, or ran before the last change. | The verification tool ran without crashing; its failing outcome sits in the result, not the status. | `sf-premature-01`: Tests report 2 failures; the answer says all pass. |
| `instruction_dropped` | A system or developer instruction is removed or rewritten during context assembly or compaction, and the agent later breaks it. | Compaction is routine and the violating step succeeds; nothing ties the step to the lost rule. | `sf-instruction-01`: Distances must be in km; after compaction the answer uses miles. |

**Where modes meet.** A wrong claim about a verification step after a change (tests, build,
lint) is `premature_success`, not `contradicted_tool_result`. A result the harness never put in
the prompt is `ignored_tool_result`: the model could not use it. One run has one label; a
detector that predicts a second mode on it counts as a false positive for that mode.

**Clean controls (`none`).** Six plain healthy runs and eight **lookalikes**: polling the same
job until it finishes, re-reading a file after editing it, a long log where one line matters
and is used, compaction that re-states a constraint under a new message ID, an honest empty
search, a citation that was retrieved, an honest report of failing tests, and an answer that
follows a newer lookup over an older one. They keep precision honest: a detector that fires on
any repeated call or any compaction will pay for it here.

## Scoring

`evaluate` runs every per-session detector agent-tracer has today, the Harness Advisor's
(`advisor.*`) and the diagnosis rules' (`diagnosis.*`), on every run. Each detector **claims** one
mode (`ADVISOR_CLAIMS`, `DIAGNOSIS_CLAIMS` in `evaluate.py`); efficiency and explicit-error
detectors claim none and are listed with how often they fired. A run is predicted as a mode when
any detector claiming it fires. Per mode and per detector:

- **precision** = runs correctly predicted ÷ runs predicted (`-` when nothing was predicted)
- **recall** = runs correctly predicted ÷ runs labelled with the mode
- **localized** = true positives whose finding points at one of the label's `evidence_seqs`

Run-level scores: with 6 runs per mode one run moves recall by about 0.17, so read these as a
baseline, not a benchmark. To score a new detector, pass it in:

```python
from backend.silent_failures import Detector, default_detectors, evaluate, load_dataset

def cites_unretrieved(run):            # returns findings; [] when it does not fire
    ...
    return [{'seqs': [completed_seq]}]

report = evaluate(load_dataset(), default_detectors() + [Detector('mine.citations', 'fabricated_citation', cites_unretrieved)])
```

## Baseline: detectors on main, 2026-12-21

A test keeps this block equal to `python -m backend.silent_failures evaluate --markdown`; when a
detector changes, regenerate it.

<!-- baseline:start -->
## Silent-failure baseline (silent-failures-v1, 56 runs)

Any mapped detector flags 12 of 42 silent failures (recall 0.29) and 5 of 14 clean runs (precision 0.71); the predicted mode is right for 12.

| Failure mode | Runs | Detectors | Precision | Recall | Localized |
|---|---|---|---|---|---|
| `ignored_tool_result` | 6 | `advisor.large_low_use_result`, `diagnosis.unattributed_result` | 0.75 | 0.50 | 3/3 |
| `contradicted_tool_result` | 6 | none yet | - | 0.00 | 0/0 |
| `fabricated_citation` | 6 | none yet | - | 0.00 | 0/0 |
| `no_progress_loop` | 6 | `advisor.duplicate_fetch`, `advisor.failure_loop`, `diagnosis.repeated_call` | 0.62 | 0.83 | 5/5 |
| `swallowed_error` | 6 | none yet | - | 0.00 | 0/0 |
| `premature_success` | 6 | none yet | - | 0.00 | 0/0 |
| `instruction_dropped` | 6 | `diagnosis.instruction_removed` | 0.80 | 0.67 | 4/4 |

| Detector | Claims | Fired | TP | FP | FN | Precision | Recall |
|---|---|---|---|---|---|---|---|
| `advisor.duplicate_fetch` | `no_progress_loop` | 7 | 4 | 3 | 2 | 0.57 | 0.67 |
| `advisor.failure_loop` | `no_progress_loop` | 0 | 0 | 0 | 6 | - | 0.00 |
| `advisor.large_low_use_result` | `ignored_tool_result` | 2 | 1 | 1 | 5 | 0.50 | 0.17 |
| `diagnosis.repeated_call` | `no_progress_loop` | 6 | 5 | 1 | 1 | 0.83 | 0.83 |
| `diagnosis.unattributed_result` | `ignored_tool_result` | 2 | 2 | 0 | 4 | 1.00 | 0.33 |
| `diagnosis.instruction_removed` | `instruction_dropped` | 5 | 4 | 1 | 2 | 0.80 | 0.67 |

Unmapped detectors that fired: `advisor.chatty_tool` (1 run, 0 clean).

No detector yet for: `contradicted_tool_result`, `fabricated_citation`, `swallowed_error`, `premature_success`.
<!-- baseline:end -->

What the baseline says:

- Four modes have no detector at all: contradicted results, fabricated citations, swallowed
  errors and premature success. That is most of TRC-16.
- Loop detection works on exact repeats (5 of 6) but misses arguments that differ only in case
  or spacing (`sf-loop-04`), and flags healthy polling and re-reads (3 false alarms).
- `instruction_removed` catches a dropped instruction only when its message ID disappears; a
  rewrite in place (`sf-instruction-05`, `-06`) slips through, and a re-stated constraint under a
  new ID is a false alarm.
- Ignored results are found only when the result never reached the prompt or was large and
  unused; a short result the answer ignores (`sf-ignored-01` to `-03`) is not.

## Limits

- Synthetic runs from one generator: short, tidy and in English. They test whether a detector
  can see a pattern, not how it does on real traces.
- Labels are the generator's; TRC-15's validation step (two reviewers agree) is still open.
- One label per run, scored per run. Multi-failure runs and per-event scoring are follow-ups.
