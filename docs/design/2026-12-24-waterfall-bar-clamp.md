# Keep Harness Advisor waterfall bars inside their track

**Date:** 2026-12-24
**Status:** Implemented
**Scope:** `frontend/src/advisorView.js` (`waterfall`), new `frontend/src/advisorWaterfallBounds.test.js`

## Problem

`waterfall()` placed each bar at `left = 100 * start / span` and gave it
`width = max(0.3, 100 * dur / span)` without looking at `left`. Two cases drew bars outside the
`.adv-wf-track` element, which has no `overflow: hidden`, so the bar spilled into the duration
column or the label column:

- A zero-length (or very short) call at the end of the session: `left = 100`, `width = 0.3`,
  so the bar ended at 100.3% of the track.
- A call whose `start_ms` is negative. The backend computes `start_ms` from `trace.started_at`
  (`backend/advisor/decompose.py`), so any call stamped before the session's recorded start
  (clock skew, imported traces) gave a negative `left`.

## Decision

A small `barBox(start, dur, span)` helper returns `{left, width}`:

1. Clip the bar to the visible axis `[0, 100]`: the part before 0 is cut off.
2. If what is left is narrower than the 0.3% minimum, widen it to 0.3% and move `left` back
   so `left + width <= 100`.

The row's `duration` (and the tooltip and label that use it) stays the real duration; only the
drawn geometry changes. Ordinary bars produce the same numbers as before.

## Trade-offs

- A call that started before the session start is drawn from 0, not from its true start. The
  axis begins at 0, so there is nowhere to the left to draw it; the duration label still shows
  the full time.
- `upstreamPct` is still a share of the full call duration. For a bar clipped at 0 the green
  upstream segment is drawn as a share of the visible part, so it is approximate in that rare case.
- Fixed in the view helper, not in CSS (`overflow: hidden` on the track), so the numbers the tests
  check are the numbers drawn, and the minimum-width bar stays visible instead of being cut off.
