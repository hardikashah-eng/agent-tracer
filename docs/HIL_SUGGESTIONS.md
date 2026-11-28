# HIL impact suggestions

The [predictor](HIL_PERF_GATES.md) says *where* a change risks hurting the
target. The suggestion module says *how to reduce it*. Every remedy comes with
a predicted score and a trade-off, and optional LLM patches are verified before
anyone sees them.

```bash
python -m backend.hil suggest                  # ranked remedies for the working tree
python -m backend.hil suggest --format md      # as a PR review comment
python -m backend.hil suggest --llm            # plus LLM-written patches that passed verification
python -m backend.hil suggest --applied ring_buffer   # record what you applied, for learning
```

MCP: `hil_suggest` (`llm`, `applied`). API: `POST /api/hil/suggest` with
`{"diff": "...", "profile_diff": [...]}` (deterministic remedies only).

## How it works

```mermaid
flowchart LR
    diff["Agent's change"] --> flags["Predictor flags<br/>pattern x hotness x headroom"]
    flags --> play["Playbook remedies<br/>per pattern"]
    play --> rescore["Re-score with each remedy<br/>predicted impact after"]
    prof["Failed HIL run:<br/>profile diff"] -. "targets slow functions" .-> rank
    rescore --> rank["Rank by saving<br/>x past confirmation"]
    rank --> out["Suggestions + combined plan"]
    rank -. "--llm" .-> llm["LLM writes a patch"]
    llm --> verify{"Applies? Scores lower?<br/>Builds and tests pass?"}
    verify -- "yes" --> patch[".hil/suggestions/*.diff"]
    verify -- "no" --> drop["Dropped, only counted"]
```

1. **Playbook.** Each flagged pattern maps to concrete remedies. Each remedy
   says what to do, the trade-off, and how to prove it is safe:

   | Pattern | Remedies |
   |---|---|
   | Host/device copy or sync | keep data on the device; async copy from pinned memory without a device-wide sync |
   | Heap allocation | allocate once at init; fixed-size ring buffer / `std::array`; task-owned pool |
   | Lock or blocking wait | lock-free SPSC queue; double buffering; move work off the real-time thread |
   | Unbounded loop | bound the loop; precompute / lookup table |
   | Large stack array | static or task-owned buffer |
   | Extra kernel launch | fuse kernels; CUDA Graph |
   | Logging in hot code | trace ring buffer; debug-only; rate limit |
   | Double precision | float with an agreed tolerance |
   | Static metric growth | find the source of the growth |

2. **Predicted impact after each remedy.** The predictor re-scores the change
   with that pattern's weight scaled by the remedy's residual: 0 removes the
   pattern, and 0.5 leaves half for remedies like async copies that only
   reduce it. A combined line shows the score if the top remedy were applied
   to every flag.
3. **Ranking.** Suggestions are ordered by predicted saving. A remedy's rank is
   scaled by how often HIL confirmed it after it was applied (0.5× to 1.5×).
4. **Targeting.** When a HIL run failed, its profile diff names the functions
   that got slower. Flags inside those functions are marked targeted and
   listed first. Functions come from diff hunk headers, and otherwise from
   scanning the current file upward from the changed line to the enclosing
   signature.
5. **Optional LLM patches.** With `--llm`, the model configured for the
   advisor's judge (`AGENT_TRACER_JUDGE=openai|anthropic`, on-prem vLLM works)
   writes a patch applying one remedy for each top suggestion. A patch is kept
   only if, in a throwaway git worktree with the agent's change applied:
   1. it applies cleanly,
   2. the predictor scores it lower, and
   3. the `verify` command in `.hil.json` passes, for example
      `{"verify": {"command": "bazel test //brake/...", "timeout_seconds": 1800}}`.

   Without a verify command, patches are only re-scored, and the output says so.
   Rejected patches are dropped and only counted. Kept patches go to
   `.hil/suggestions/` for the agent to review and `git apply`. The working
   tree is never modified.
6. **Learning.** `hil suggest --applied <remedy>` records the remedy for the
   affected tasks. The next decisive HIL result for those tasks confirms it
   (no regression) or not, and the calibration ledger keeps per-remedy counts
   that feed the ranking.

A failed `hil run` also prints the top suggestion, for example:
`Suggestion (HIL profile: compute_torque +20.0%): allocate once at init and reuse
for the heap allocation in runtime path — predicted brake_10ms impact 0.56 → 0.00.`

## Guardrails

- No remedy raises budgets, edits scenario lists or changes benchmark configs.
- No remedy skips work, drops frames, disables features or changes outputs.
- Remedies that change numerics (double → float) say so and need an agreed
  tolerance; for safety code, review.
- LLM prompts carry these rules, and code sent to the model passes through the
  same secret redactor as the judge. Prefer an on-prem endpoint for proprietary
  code.

## Limitations

- Predicted savings come from the same pattern model as the predictor. They
  rank options; HIL measurements decide.
- The playbook is generic C/C++/CUDA guidance. Extend it with your own remedies
  in `backend/perf/suggest.py`.
- LLM patches change one file and are kept only when verified; they still need
  review like any other change.
