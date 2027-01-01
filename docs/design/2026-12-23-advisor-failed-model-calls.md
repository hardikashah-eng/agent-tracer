# Failed model calls in the Harness Advisor timeline

Date: 2026-12-23 · Area: Harness Advisor, `backend/advisor/model.py`, `backend/advisor/decompose.py`

## Problem

Each analysed session carries a `timeline` that the Advisor panel draws as a latency
waterfall. [HARNESS_ADVISOR.md](../HARNESS_ADVISOR.md) promises "failures outlined", and tool
bars get their real outcome (`ok: c.ok`). Model bars did not: `decompose()` wrote `'ok': True`
for every model call, because `LLMCall` had no outcome field. A model call that ended in
`llm.error` (a 429 from the SDK instrumentation, a failed OTLP `chat` span, an API failure in an
imported log) was drawn as a normal bar with no "failed" tooltip, and `--format json` reports said
`ok: true` for it.

## Change

- `LLMCall` gains `ok: bool = True`. `build_trace` sets it with the same `is_failure(kind, payload)`
  test tool calls already use: an `llm.error`/`llm.failed` end, or an `llm.after` whose payload
  reports `error`, `exception`, `success: false` or a failed `status`.
- `decompose()` writes `'ok': c.ok` for model rows. The frontend already reads `ok` for every row.

## Trade-offs and assumptions

- The field has a default, so code that builds `LLMCall` directly keeps working and still means
  "succeeded" unless told otherwise.
- Only the timeline uses the new field. Summary counts (`tool_failures`, the tool scorecard) stay
  tool-only; counting model failures there would change verification metrics and ledger
  baselines, which is a larger decision.
- Failure detection is the existing `is_failure` heuristic, so a payload with a non-empty `error`
  field counts as failed even on an `llm.after` event, exactly as for tools.

## Follow-ups

- A model-failure count in the session summary and in `session_metrics`, if wanted.
- The tooltip could show the error class, as the judge prompt does for tools.
