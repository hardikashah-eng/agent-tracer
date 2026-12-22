# Keep tiny priced costs in usage buckets

Date: 2026-12-22
Status: proposed

## Problem

`backend/usage.py::_finish` rounded every bucket's `reported_cost_usd`, `inferred_cost_usd`
and `cost_usd` to 6 decimal places, while `infer_cost` prices one call to 8. A model, tool,
session or whole report whose priced cost is under $0.0000005 (for example 3 input tokens at
$0.10 per million, or a provider-reported embedding cost of $0.0000002) came out as `0.0`.

Effects on `main`:

- JSON (`/api/usage`, `python -m backend.usage --json`): the bucket's cost reads 0 although
  its calls were priced; `calls[]` still shows the real per-call cost, so the two disagree.
- Markdown: the cost cell prints `-` and the Source column drops `inferred`/`reported`
  (it is built from the rounded values), so the bucket looks unpriced, yet it is not counted
  as `unpriced` either.
- Ranking: the bucket ties with free/unpriced ones on cost.

## Change

Round bucket sums to `COST_DECIMALS = 8`, the same precision `infer_cost` uses for one call
(one token at $0.01 per million). Rounding still removes float noise such as
`0.1 + 0.2 = 0.30000000000000004`.

## Alternatives considered

- Drop rounding entirely: exposes float noise in JSON and in exact-equality tests.
- Track priced-call counts per source and build the Source column from them: more robust
  for exactly-zero reported costs, but adds keys to every bucket in the public JSON. Left as
  a follow-up.

## Interaction with PR #105

PR #105 changes `_money` to print sub-$0.0001 amounts (`$0.000300`, `<$0.000001`). Its
`<$0.000001` branch is only reachable for bucket totals once `_finish` stops zeroing them,
so the two changes complement each other. They touch different hunks.

## Limits

- A reported `cost_usd` below $0.000000005 still rounds to 0.
- A call that reports `cost_usd: 0` still shows Source `-`; deciding whether "reported free"
  should read `reported` is a separate behaviour change.
