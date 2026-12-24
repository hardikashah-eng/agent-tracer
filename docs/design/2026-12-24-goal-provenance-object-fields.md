# Goal & provenance tab: structured telemetry no longer blanks the app

Date: 2026-12-24 · Scope: `frontend/src/GoalProvenance.jsx` · Status: proposed

## Problem

The "Goal & provenance" tab of the operation drawer renders fields that come straight from
caller-supplied telemetry:

| Field | Source |
| --- | --- |
| Original goal | `agent.start` `payload.goal.text`, or `payload.task` |
| Assessor | `goal_alignment.assessor` |
| Check detail | `goal_alignment.checks[].detail` |
| Source, type, version | prompt message `source_id`/`source`/`id`, `source_type`/`category`, `content_hash` |

`goalProvenance.js` passes these through unchanged, and the JSX rendered them as React children.
Ingested events can carry any JSON, so a harness that starts a run with
`{"task": {"prompt": "...", "repo": "web"}}`, reports `"assessor": {"name": "scope-validator"}`, or
tags a message with `"source_id": {"uri": "..."}` hands React a plain object. React throws
("Objects are not valid as a React child"). The app has no error boundary, so opening the tab
unmounts the whole UI and leaves a blank page until reload. A numeric `content_hash` threw a
`TypeError` on `.slice`, with the same result. A structured check `detail` did not crash but
rendered as `[object Object]`.

The in-repo producers (example agent, Claude Code and Codex importers) send strings, which is why
this went unnoticed. External harnesses through `POST /api/external/sessions/{sid}/events` are not
constrained.

## Change

- New pure module `frontend/src/goalProvenanceText.js`:
  - `cellText(value, fallback)`: strings as-is, numbers and booleans as text, objects and arrays as
    compact JSON, `fallback` for `null`, `undefined` and `''`; cut to 500 characters with `…`.
  - `shortHash(value)`: first 12 characters of `cellText`, or the fallback.
- `GoalProvenance.jsx` renders the goal, goal ID, assessor, check detail, unresolved IDs, source
  ID, source type, hash and composition type through these helpers.
- `frontend/src/goalProvenanceText.test.js` (node, no FastAPI): shows that main's render
  expressions hand React objects and that `.slice` throws, checks the helper output, and checks
  that the JSX no longer contains the raw render expressions.

## Trade-offs and assumptions

- Fixed at render time, not in `goalProvenance.js`: the status logic there compares raw values
  (`goal_id` equality, evidence IDs) and is under change in open PR #215; leaving it alone keeps
  both changes independent.
- Structured values are shown as JSON rather than rejected or hidden, so the user still sees what
  the harness sent. The 500-character cap keeps a huge `task` (for example a whole message list)
  from flooding the drawer; the full value is still in the Content tab and the event inspector.
- A goal ID of `0` was previously rendered as a bare `0`; it is now omitted like other falsy IDs.
- No error boundary is added. One would contain this whole class of crash, but it changes app
  structure in `main.jsx`/`sidecar.jsx`, which many open PRs touch; it is a follow-up.

## Not covered

Other drawer tabs (`SpanDetails.jsx` Overview `model`, `spanInsights` fields) can have the same
problem with structured values; they are left for a separate change because open PRs touch them.
