# Flame chart: close spans on `.interrupted` and `.incomplete`

## Problem

The Claude Code and Codex importers end a session whose last tool call never returned with
`tool.incomplete` (one per open call, `call_id` set) and `agent.interrupted` (`call_id` null,
name = source). The OTLP/OpenInference importer writes `llm.incomplete` / `tool.incomplete`
for a span with no end time. `buildSpans` in `frontend/src/flame.js` only closed spans on
`after`, `error`, `failed`, `completed` and `cancelled`, so for these finished, imported
sessions:

- the agent span and the unanswered tool span stayed `open`, with the drawer reading
  "Awaiting completion; details update as events arrive." although no event will arrive;
- the closing events were listed again under "Other events and markers".

## Change

- `interrupted` and `incomplete` are closing phases. A span they close gets
  `open: false`, `unfinished: true`, `error: false` and `status` set to the phase.
  Usage on the closing event (OTLP `llm.incomplete` carries it) is still read.
- Every span now has a `status`: `open`, `completed`, `failed`, `interrupted` or `incomplete`.
- `spanStatusText(span)` gives one wording for the bar tooltip and the details drawer.
  Interrupted: "Interrupted: the run ended before this operation finished." Incomplete:
  "Did not complete: no result was captured before the trace ended." A span with no
  closing event still reads "Awaiting completion…".
- Unfinished calls keep the `⋯` mark on the bar and are left out of "Longest observed call",
  because their end is when the trace stopped, not when the call finished.

## Trade-offs and assumptions

- Matching is unchanged: by `call_id` when present, else by family and name. `agent.interrupted`
  has no `call_id`, so it closes the single open agent span with the same name, as
  `agent.completed` already did.
- An unfinished span's width still runs to the closing event's timestamp (the importer's last
  timestamp). That is the observed window, not a duration.
- `agent.cancelled` keeps its existing "completed, not failed" handling; this change does not
  give it its own wording.

## Not covered

- A session the server marks `interrupted` on restart (`backend/tracer.py`) gets no closing
  event, so its open spans still read "Awaiting completion". Fixing that needs the session
  status passed to the flame chart.
