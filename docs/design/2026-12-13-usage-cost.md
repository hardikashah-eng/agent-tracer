# Token and cost totals per model and tool

## Problem

Agent Tracer shows tokens and `cost_usd` for one call at a time in the flame chart
drawer, and the Harness Advisor reports input-token budgets across sessions. Nobody can
answer the first question a developer asks after a run: *how many tokens and how much
money did this run spend, on which model, and which tools were slow or failing?* Most
SDKs report tokens but not cost, so the flame chart's cost view is usually empty.

## Goal and competitive gap

- Langfuse infers cost from ingested usage with per-model price definitions (regex match,
  price per usage type, pricing tiers), and reports totals per trace, user and model:
  <https://langfuse.com/docs/observability/features/token-and-cost-tracking>,
  tiers: <https://langfuse.com/changelog/2025-12-02-model-pricing-tiers>.
- LangSmith calculates token-based costs from a model price map:
  <https://docs.langchain.com/langsmith/calculate-token-based-costs>.
- Both need their server (cloud or self-hosted Postgres/ClickHouse). Agent Tracer should
  give the same totals on a laptop from the SQLite file, from the CLI or the API, with no
  account, and be explicit about which costs were reported and which were inferred.

## Goals

- Per session and across sessions: totals per model and per tool (calls, errors, input,
  output, cached, reasoning, total tokens, reported cost, inferred cost, time).
- A user-supplied price table with regex match, cached-input price and input-size tiers.
- Never estimate tokens from text; keep missing values out of totals and list unpriced models.

## Non-goals

- Shipping or maintaining provider prices (they change and depend on contracts).
- A UI panel (the API is ready for one; the drawer already shows per-call values).
- Fleet-wide cost allocation, which belongs to AIInfraTools' harness-ledger.

## Design

`backend/usage.py`:

- `call_usage(payload)` normalises the usage aliases already accepted by the flame chart
  and adds reasoning and total tokens; a bare number is a total.
- `_pair_calls(events, family)` pairs `llm.*` and `tool.*` start and completion events by
  `call_id`, falling back to name order, and keeps completions without a start and open calls.
- `load_prices` validates the table; `match_price` picks the first matching entry;
  `infer_cost` charges uncached input, cached input and output, after applying the highest
  tier whose `min_input_tokens` the call reaches.
- `session_usage` and `sessions_usage` build buckets per model and per tool, ranked by cost,
  then tokens, then calls. `to_markdown` renders the report; `main` is the CLI.

```mermaid
flowchart LR
    ev[(Session events)] --> pair[Pair start and completion]
    pair --> u[call_usage]
    u --> c{cost_usd reported?}
    c -- yes --> rep[reported]
    c -- no --> p{price table match?}
    p -- yes --> inf[inferred]
    p -- no --> un[unpriced]
    rep & inf & un --> b[Buckets per model / per tool / per session]
    b --> api[/GET /api/sessions/id/usage/]
    b --> cli[python -m backend.usage]
```

## Alternatives

- Bundle a price list (as Langfuse does): more convenient but silently wrong when prices
  change; left as a decision for later, with the example file as the starting point.
- Estimate tokens from characters when usage is missing: rejected, the drawer and Langfuse
  both refuse to estimate, and mixing estimates into money totals misleads.

## Testing

`tests/test_usage.py`: usage aliases and invalid values, cached-subset and tier pricing,
price table validation, per-model and per-tool buckets (reported beats inferred, response
model beats event name, open calls, unpriced models), pairing without call IDs, the
multi-session rollup and Markdown, the CLI, the example price table, and both API routes
including a broken `AGENT_TRACER_PRICES`.

## Risks

- A wrong price table gives wrong money: every inferred number is labelled and the report
  notes that the table is the user's.
- Regex order matters; the docs say the first match wins.
