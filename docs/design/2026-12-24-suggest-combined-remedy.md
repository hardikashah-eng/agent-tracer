# HIL suggestions: `combined` names the remedy it scored

Date: 2026-12-24 · Scope: `backend/perf/suggest.py` (`suggest_for_edits`) · Status: proposed

## Problem

`suggest_for_edits` builds `combined` ("apply the top remedy for every flag") by keeping, per
pattern, the smallest residual among the suggestions' top remedies and scoring the change with
that residual. The loop stored the pair as `min(previous_residual, residual), rid`, so the
residual was the minimum but the remedy id was always the last one seen.

Suggestions for the same pattern can rank different remedies first: confidence from HIL
calibration multiplies each remedy's saving, and saving is not linear in the residual when a
task has several flagged edits. With `keep_on_device` (residual 0.0) on one task and
`async_pinned` (residual 0.5) on a later one, `combined.remedies` said `async_pinned` while
`combined.score_after` was the score only `keep_on_device` reaches. `combined` is returned by
`hil suggest`, the `hil_suggest` MCP tool and the suggest API, so an agent could apply the
partial remedy expecting the full saving.

## Change

Keep the `(residual, remedy)` pair together: replace the stored pair only when a strictly
smaller residual turns up. On a tie the first suggestion's remedy (the higher-ranked one) stays.

## Trade-offs and assumptions

- `combined` still names one remedy per pattern, the one the score models. Listing every
  suggestion's top remedy would describe a plan whose score was never computed.
- Ties on residual keep the higher-ranked suggestion's remedy; before, the last one won.
  Scores are unchanged either way.
- No change to ranking, per-suggestion remedies or `score_after`.

## Follow-ups

- `combined` could say which pattern each remedy is for (`{pattern: remedy}`), which would make
  the per-pattern choice explicit; that changes the response shape, so it is left out here.
