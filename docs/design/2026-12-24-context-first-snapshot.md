# Context Evolution Explorer: compare the first snapshot with an empty prompt

Date: 2026-12-24 · Status: proposed · Area: `frontend/src/main.jsx` (ContextExplorer)

## Problem

The Context Evolution Explorer diffs the selected context snapshot against the "previous snapshot".
For the first snapshot there is no previous one, but the code clamped the index with
`Math.max(0, index - 1)`, so the first snapshot was compared with itself. A run with a single model
call, or any run where the first column is selected, showed "+0 added · 0 estimated tokens" and
"No message changes between selected snapshots", although the first prompt is where every message
enters the context. The token delta already had a `prior?.… || 0` fallback for "no prior", which the
clamp made unreachable.

## Change

- New `frontend/src/contextComparison.js` holds the snapshot choice and the message diff as a pure
  function: active = selected index or latest; prior = explicit baseline, else the snapshot before
  the active one, else `null` (empty prompt). It returns added / removed / changed messages and the
  estimated-token delta.
- `ContextExplorer` calls it; rendering is unchanged.
- `frontend/src/contextComparison.test.js` covers one snapshot, the first of two, later snapshots,
  an explicit baseline, no snapshots and out-of-range indexes.

This matches how `spanInsights.js` (prior is `null` for the first snapshot) and the Context
Efficiency Analyzer (`snaps[i-1]?.… || []`) already treat the first snapshot.

## Trade-offs

- The first snapshot now lists every message as "added". That is the correct reading of the
  first outbound prompt, but it can be a long list for large system prompts.
- An explicit "Compare from" choice still wins, including choosing the same snapshot as "To".
- Logic moved out of the single-line JSX component into a module so it can run under `node --test`
  without React; the component's markup is untouched to avoid conflicts with open PRs.
