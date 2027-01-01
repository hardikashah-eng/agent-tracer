# Flame chart and drawer: read the same usage aliases as the usage report

## Problem

`frontend/src/spanInsights.js` `usageDetails` feeds the flame chart's "Reported tokens"
measure and the drawer's "Tokens & cost" tab. `backend/usage.py` `call_usage` feeds
`python -m backend.usage` and `/api/sessions/{id}/usage`. `docs/USAGE_COST.md` says the
backend reads tokens "using the same aliases as the flame chart", but the two had drifted:

| Payload | Usage report | Flame chart / drawer (before) |
|---|---|---|
| `{"tokens": 1200}` (bare count) | total 1200 | no measurement, bar hidden |
| `usage.total` | total | ignored |
| `usage.cached`, `cached_input`, `cache_read_input_tokens` | cached | "Not captured" |
| `usage.reasoning` | reasoning | "Not captured" |

So the same call showed tokens in the report and nothing in the chart. The in-repo
importers and auto-instrumentation also write `cached_tokens`, so their sessions were not
affected; hand-emitted events (`tracer.emit`, the external ingest API) were.

## Change

Only the `return` line of `usageDetails` changes. A bare number in `tokens`/`usage` is a
total. The extra aliases are appended after the existing ones, so a payload that already
has `total_tokens` or `cached_tokens` reads exactly as before. Validation is unchanged:
only finite, non-negative numbers count.

## Trade-offs and assumptions

- **Precedence kept, not copied.** The backend reads `total` before `total_tokens` and
  `usage` before `tokens`; the frontend keeps its own order. They only differ when a
  payload carries two conflicting values, and changing the frontend order would touch the
  line open PR #140 edits.
- **`cache_read_input_tokens` is shown as reported**, as a subset of input, which is the
  repo's convention (`docs/USAGE_COST.md`, both Anthropic normalizers). Raw Anthropic
  usage sent by hand, whose `input_tokens` excludes cache reads, is out of scope here.
- No backend change, no new dependency.

## Tests

`frontend/src/usageAliases.test.js` (node:test, no React): four of five tests fail on
main; the fifth pins the unchanged precedence and invalid-value handling.
