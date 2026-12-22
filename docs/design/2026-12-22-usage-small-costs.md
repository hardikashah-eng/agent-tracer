# Usage report: show costs under $0.0001

Date: 2026-12-22 · Scope: `backend/usage.py` (`_money`) · Status: proposed

## Problem

`to_markdown` formats every cost with four decimals. A priced call to a cheap model
(200 input + 10 output tokens at $0.15 / $0.60 per million tokens costs $0.000036)
prints as `$0.0000`, while the Source column next to it says `inferred`. The report
looks like the price table matched but charged nothing, and several cheap rows all
read `$0.0000` even though they are ranked by real cost.

## Change

`_money` keeps four decimals from $0.0001 up (unchanged output for every existing
report), uses six decimals below that, and prints `<$0.000001` for a non-zero amount
smaller than that. Zero still prints `-`.

Six decimals matches the precision the report already stores: `_finish` rounds every
cost to 6 decimals, so nothing smaller than $0.000001 reaches the formatter from a
report.

## Trade-offs and assumptions

- Mixed precision in one column ($0.0123 next to $0.000036) is less tidy than a fixed
  width, but a fixed six-decimal column would change every existing report and
  snapshot for no gain on normal costs.
- JSON output is unchanged; only the Markdown rendering changes.
- `-` still means "zero or no cost" for both reported and inferred totals; telling a
  reported $0 apart from "no cost data" is out of scope.

## Follow-ups

- `_finish` rounds sums to 6 decimals, so a priced bucket below $0.0000005 becomes 0,
  prints `-` and drops `inferred` from its Source column. Rare in practice.
