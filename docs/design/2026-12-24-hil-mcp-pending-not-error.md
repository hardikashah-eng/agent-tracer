# HIL MCP: a still-running job is not a tool error

Date: 2026-12-24 · Scope: `backend/hil/mcp_server.py` (`handle`, `hil_wait` description) · Status: proposed

## Problem

The HIL MCP server sets `isError` for every result whose code is not 0 or 1. Exit
code 5 covers both real trouble (rig failures after retries, a cancelled job, a farm
that refused to cancel) and plain waiting: `hil_wait` returns status `pending`, code 5,
when its timeout ends before the rig finishes, and `hil_status <job>` polls with a zero
timeout, so it returns `pending` for every job that is still running.

Both are expected in normal use. `hil_run` defaults to background mode "because a HIL
job outlasts a tool call", `hil_wait` defaults to 5 minutes, and the summary for
`pending` tells the agent to run `hil wait` again later. Reporting that as a tool error
invites an MCP client or agent to treat the job as failed and resubmit it (spending rig
budget) or give up on it.

## Change

- `handle` keeps `isError` false when the result's status is `pending`. Every other
  code-2..5 outcome (`infra_failed`, `cancelled`, `not_cancelled`, configuration errors)
  still sets it.
- The `code` field and the CLI exit code stay 5, as `HIL_AGENT_LOOP.md` documents.
- The `hil_wait` tool description and `HIL_AGENT_LOOP.md` say that `pending` is not an
  error and to call `hil_wait` again.

## Trade-offs and assumptions

- Keyed on `status == 'pending'` rather than on the code, because code 5 is shared with
  real failures. `pending` is only produced by `core.wait`/`core.poll` for a job the rig
  has not finished.
- `cancelled` stays an error over MCP: the job will never produce a verdict, so the agent
  has to act (resubmit or ask a person). That is a judgement call; the doc lumps it under
  code 5 with pending.
- The change is in the MCP layer only; hooks and the CLI are unaffected.

## Tests

`tests/test_hil_mcp_pending_not_error.py` drives the server through `handle` against a
mock rig that never finishes: `hil_wait` timeout and `hil_status` poll are not errors,
code stays 5, and a cancelled job is still an error.
