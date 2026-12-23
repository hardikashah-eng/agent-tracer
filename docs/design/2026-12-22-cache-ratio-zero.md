# Cache-read ratio: 0 cached is 0.0, not n/a

Date: 2026-12-22 · Status: implemented

## Problem

The Harness Advisor showed the cache-read ratio as `n/a` (Markdown), `–` (HTML and the web panel) whenever a run
reported input usage but cached nothing. Both `decompose()` (per session) and `analyze_sessions()` (run summary)
tested `if reported_input and cached`, so a measured `0` cached tokens was treated the same as "the provider never
reported cache use". The one case where the ratio matters most (no prompt caching at all) was hidden.

## Change

- `decompose()` tracks `cache_reported`: true once any LLM call has `cached_tokens is not None`
  (`read_usage` returns `None` when no cache field was present, `0` when the provider reported 0).
  The ratio is `cached / reported_input` when `reported_input and cache_reported`, else `None`.
- `analyze_sessions()` treats cache use as reported when any session has a ratio or any cached tokens,
  and uses the same `reported and cache_reported` test.

## Semantics after the change

| Input usage reported | Cache usage reported | Ratio |
|---|---|---|
| no | any | `None` |
| yes | no (field absent) | `None` |
| yes | yes, 0 tokens | `0.0` |
| yes | yes, N tokens | `N / input` |

The summary is a strict superset of the old behaviour: every run that had a ratio before has the same ratio now.

## Trade-offs

- In a session that mixes calls with and without a cache field, the ratio still divides by all reported input,
  as before. Restricting the denominator to calls that reported cache use would be more exact but changes existing
  numbers; left for a follow-up.
- No new key in `token_budget`; the summary derives "reported" from per-session ratios to keep the payload stable.
