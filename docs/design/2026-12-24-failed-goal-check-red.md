# Goal provenance: a failed reported check is red, not amber

Date: 2026-12-24 · Scope: `frontend/src/goalProvenance.js` (`goalProvenance`) · Status: proposed

## Problem

The README's goal-alignment legend says: "Red signals failed reported checks or a
mismatched goal ID. Amber marks incomplete/unverified evidence." The code only looked
at check results inside the branch that also required the full evidence chain: an
original goal ID matching the assessment's, an `assessor`, a snapshot linked to the
call by `call_id`, and at least one resolvable `evidence_source_ids` entry. When any
link was missing, `"passed": false` was never read and the call showed
**🟠 Amber · Needs review**. Meanwhile the detail tab listed the check as `FAIL`.

The most common case is a tool call. `spanInsights` only picks a context snapshot for
LLM spans, so a tool span is never `linked`. A harness that reports a failed scope check
on a tool call could never get a red bar. The same happened when the assessment left
out `assessor` or the evidence IDs, or when the run had no goal ID. A goal-ID mismatch,
in contrast, was red with no evidence at all.

## Change

- The full-linkage test becomes one value, `complete`. It still gates **green**: every
  valid check passed *and* `complete`.
- Any valid check with `passed === false` makes the status **red** (`drift`) whether or
  not `complete` holds. When linkage is incomplete, the reason says so ("…not fully
  linked to the original goal and source evidence; review it"). This keeps the detail
  tab honest about the weaker evidence.
- A goal-ID mismatch is still red and still takes precedence. Unresolved decision
  citations still cannot downgrade red, which was already the rule.

## Trade-offs and assumptions

- **Assumption:** the README legend is the intended contract. Evidence linkage exists so
  that an unverified *pass* cannot show green. A reported *failure* is a stop-and-look
  signal even when its evidence chain is partial, so hiding it as amber is the worse
  error. The README needs no edit because it already describes the new behaviour.
- More bars can turn red. These are calls whose harness reported a failed check, and
  before this change they were hidden as amber.
- Only boolean `passed: false` counts. A string `"false"` is still treated as an
  unchecked assertion and stays amber, as the existing test requires.
- No backend, payload or API change. `GoalProvenance.jsx` and `FlameChart.jsx` already
  render whatever `status`/`reason` they get.

## Tests

`frontend/src/goalProvenanceFailedChecks.test.js`: 6 of its 9 cases fail on main
(tool span with no snapshot, missing assessor, missing or unknown evidence IDs, no goal
ID, unresolved citation). The other three pin behaviour that must not change: the
fully linked failure, green still needing full linkage, and a non-boolean check.
