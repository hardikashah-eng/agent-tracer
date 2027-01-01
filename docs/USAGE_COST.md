# Token and cost totals

`agent-tracer` adds up the provider-reported token usage of every model call and
tool call in a session, and shows it per model and per tool.

```bash
python -m backend.usage --db data/agent-tracer.sqlite3            # all sessions, Markdown
python -m backend.usage --db data/agent-tracer.sqlite3 --session <id> --format json
python -m backend.usage sessions/*.json --prices my-prices.json    # exported session files
```

API: `GET /api/sessions/{id}/usage` (per call, per model, per tool) and
`GET /api/usage?session_id=a&session_id=b` (all captured sessions when omitted; a repeated ID
counts once).

## Where the numbers come from

- **Tokens** are read from the completion event's `usage` (or `tokens`) using the
  same aliases as the flame chart: `input_tokens`/`prompt_tokens`,
  `output_tokens`/`completion_tokens`, cached input (`cache_read_input_tokens`,
  `prompt_tokens_details.cached_tokens`), cache writes
  (`cache_creation_input_tokens`) and reasoning
  (`completion_tokens_details.reasoning_tokens`). Cached, cache-write and
  reasoning tokens are subsets and are never added twice. Calls with no usage add nothing; text is
  never turned into an estimated token count.
- **Model** is the completion payload's `response_model` or `model`, else the
  event name.
- **Cost** is `cost_usd` when the event reports it (`reported`). Otherwise, if a
  price table is loaded and the model matches, it is computed from the tokens
  (`inferred`). Anything else is listed under `unpriced_models`.

## Price table

Set `AGENT_TRACER_PRICES=/path/to/prices.json` (API and CLI) or pass
`--prices` (CLI). Prices are USD per million tokens; `match` is a
case-insensitive regular expression and the first match wins.

```json
{"models": [
  {"match": "^example-large", "input": 3.0, "output": 15.0, "cached_input": 0.3,
   "cache_write_input": 3.75,
   "tiers": [{"min_input_tokens": 200000, "input": 6.0, "output": 22.5}]},
  {"match": "^my-vllm-", "input": 0.0, "output": 0.0}
]}
```

Cache reads are charged at `cached_input` and cache writes at
`cache_write_input`; either falls back to `input` when absent. Some providers
charge a premium to write a prompt cache (Anthropic lists 1.25x base input for
5-minute writes and 2x for 1-hour writes), so set `cache_write_input` or those
calls are under-counted. One rate covers all writes for a model; use the rate for
the cache lifetime you mostly use.

A tier applies to one call when its input tokens reach `min_input_tokens`.
`examples/prices.example.json` is a placeholder to copy; agent-tracer ships no
provider prices, because they change and depend on your contract.
