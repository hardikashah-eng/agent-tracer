# Session overview: what did my last runs do?

```bash
python -m backend.overview --db data/agent-tracer.sqlite3            # latest 20 runs
python -m backend.overview --status failed --since-hours 24          # failures today
python -m backend.overview -q login --errors -n 50                   # text + had errors
python -m backend.overview --format json | jq '.sessions[0].headline'
```

```
SESSION    STATUS          AGE     TIME  LLM TOOL ERR    TOKENS  SUMMARY
7f3c2a91e… failed           4m   1m 15s    1    3   2       120  search: upstream timeout | Fix the login tests
a91be0c3d… completed       38m    12.3s    4    6   0     8,412  Refactor parser
2 of 2 sessions shown (completed 1, failed 1).
```

When `--limit` (default 20) cuts the list, the last line says so:
`20 of 143 matching sessions shown; 143 in total (...). Raise --limit to see more.`

API: `GET /api/overview?status=failed&status=interrupted&q=login&errors=true&since=<epoch s>&limit=50`.

Each row has the session's status, goal (from `agent.start` `goal` or `task`),
start and end time, duration, model and tool call counts, the models and the
five most used tools, error count with the first error's event and message,
calls that never finished, the last event, provider-reported input and output
tokens and reported `cost_usd`, and a one-line `headline` such as:

> Failed after 1m 15s: 1 model and 3 tool calls; 2 errors, first in search: upstream timeout; 1 call never finished.

`q` matches the session ID, goal, metadata, model and tool names and the first
error message, case-insensitively. Metadata keys and values match as written, so
non-ASCII text, quotes and Windows paths such as `C:\work` are found as typed. Analysis sessions (paired trials,
interventions) are hidden. Tokens and cost are blank, not zero, when no event
reported them. Each input/output token subtotal is independently observed;
`token_coverage` gives the reported and observed call counts per field.
`total_tokens` is null unless both fields cover all observed calls, including
unfinished calls. The table shows input/output subtotals with coverage when
the total is unknown. Reported zero is distinct from absence. Conflicting
measurements for the same identified call and field are unreported.
