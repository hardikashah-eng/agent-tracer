# HIL HTTP runner: malformed farm answers and job ID quoting

Date: 2026-12-22. Scope: `backend/hil/runners.py` (`HttpRunner`).

## Problem

`HttpRunner._call` is the one path every farm call goes through. Three gaps:

1. A 200 answer that is not JSON (a proxy sign-in page, an empty body, truncated output)
   raised a raw `json.JSONDecodeError`. The CLI and MCP server only catch `HilError`, so the
   agent saw a traceback, and `core.wait` could not treat it as a transient farm problem.
   A 200 answer that is JSON but not an object (a list, a string) got through and later
   crashed `core.wait` with `AttributeError` on `st.get(...)`.
2. `submit` indexed `['job_id']`, so an answer without one raised `KeyError`.
3. Job IDs went into the URL path unquoted, so an ID containing `/`, `?`, `#`, `%` or a space
   reached a different endpoint than intended (for example `/jobs/../admin`).

## Change

- `_call` reads the body inside the existing `try`, then parses it. A parse failure (`ValueError`,
  which covers `JSONDecodeError` and bad UTF-8) or a non-object answer raises `HilError(..., 5)`,
  with the method, path and the first 200 characters of the body.
- `submit` requires `job_id` to be a non-empty string (as `docs/HIL_RUNNER_MCP.md` specifies) and
  raises `HilError(..., 5)` otherwise.
- `status` and `cancel` build the path with `urllib.parse.quote(job_id, safe='')`.

## Why exit code 5

Code 5 is the module's code for farm and infrastructure problems (unreachable, 5xx). A garbled
answer is the farm's (or something in front of it) fault, not the change's. `core.wait` already
treats code 5 from `status` as transient and keeps polling, which is the right reaction to a proxy
hiccup.

## Trade-offs

- A farm that returns a numeric `job_id` is now rejected instead of being accepted; the spec says
  string, and a numeric key would not round-trip through the JSON state file anyway.
- If `submit` fails because `job_id` is missing, the farm may still have queued the job; nothing
  records it locally, so it is not counted against `budget.jobs_per_session`.
- Quoting changes the URL for IDs that contain reserved characters. Farms that issue plain
  `[A-Za-z0-9._-]` IDs see no difference.
