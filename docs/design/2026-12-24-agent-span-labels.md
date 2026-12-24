# Labels on flame bars that have no call ID

## Problem

`buildSpans` (frontend/src/flame.js) names a span whose start event carries no
call ID `event-<seq>`. The tracer gives every `tool.*`/`llm.*` call an ID, but
not `agent.start`, so the agent run bar (and any span from a harness that sends
no IDs) has such a synthetic ID. The Labels tab sent it as `call_id`; the server
looks calls up by recorded `call_id`, finds none, and answers 404
`No call event-1 in this session`. **Mark correct** / **Mark wrong** on the run
bar always failed, and its list asked for `?call_id=event-1`, so it was always
empty.

## Decision

Map the synthetic ID back to the start event in `frontend/src/labels.js`:

- `labelTarget(spanId)`: `event-<n>` (n ≥ 1) → `{seq: n}`, anything else →
  `{call_id}`. `labelRequest` spreads the target into the body, so the server
  stores an event label (`type: event`, `kind: agent.start`).
- `labelsQuery` / `labelsFor`: a call target keeps `?call_id=`; a seq target
  lists the session's labels and keeps the event labels for that seq.

`SpanLabels.jsx` changes only its `load` line and one import line.

## Alternatives not taken

- Pass `span.event.seq` from `SpanDetails.jsx`: the cleaner contract, but that
  line sits next to a line open PR #143 rewrites, so the branches would conflict.
- Resolve `event-<n>` on the server (`labels.py` / `main.py`): both are under
  active change in other PRs, and the synthetic ID is a frontend convention.
- Label the whole session from the run bar: nested agents would all collapse
  onto one session label.

## Trade-offs

- A harness whose real call ID is literally `event-<n>` would have that call's
  labels go to event `n`. Tracer IDs are 32-hex, and the importers use provider
  IDs, so this needs a deliberate choice of ID.
- Seq targets list every session label and filter in the browser; label counts
  per session are small.
