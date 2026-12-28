# Human labels on runs and calls

While you debug, record what you concluded: this tool call was wrong, this answer
scores 0.4, the root cause was `bad-tool-args`. Labels sit beside the trace in
the same SQLite file and never change the recorded events.

In the UI, click a call in the flame chart and open the **Labels** tab: **Mark
correct**, **Mark wrong**, or any name and value with an optional comment.

API:

```bash
# one call (call_id), one event (seq) or, with neither, the whole session
curl -X POST localhost:8000/api/sessions/<id>/labels -H 'Content-Type: application/json' \
     -d '{"name": "correct", "value": false, "call_id": "<call id>", "comment": "empty query"}'
curl localhost:8000/api/sessions/<id>/labels                 # list (add ?call_id= to filter)
curl -X DELETE localhost:8000/api/sessions/<id>/labels/<label id>
curl 'localhost:8000/api/labels?format=summary'               # counts per label name
curl 'localhost:8000/api/labels?format=jsonl&name=correct'    # export
```

CLI:

```bash
python -m backend.labels export --db data/agent-tracer.sqlite3 -o labels.jsonl
python -m backend.labels summary --db data/agent-tracer.sqlite3
```

## Values

| Type | Examples | Summary |
|---|---|---|
| boolean | `true`, `false` | count of true and false |
| numeric | `0.8`, `4` | mean, min, max |
| categorical | `"bad-tool-args"` (1-200 characters) | count per value |

Names are 1-64 letters, digits, `_ . : -`. Comments are up to 2,000 characters.
Each exported line carries the label, its target (type, seq, call ID, kind,
name), the session status, the kinds of the labelled events and the call's
duration, so the file can seed a regression set or an evaluation dataset.

## Limits

- No sign-in: the author field is whatever the client sends. The API is for a
  trusted local machine, like the rest of Agent Tracer today.
- Labels of sessions removed by retention are deleted the next time
  `GET /api/labels` runs.
- No label schemas, annotation queues or reviewer assignment yet.

Mixed label types under one name are a rubric conflict. The summary emits
`type_conflict: true` and `values_by_type` (typed values with their counts),
not a single pooled category or mean. Single-type summaries are unchanged.
