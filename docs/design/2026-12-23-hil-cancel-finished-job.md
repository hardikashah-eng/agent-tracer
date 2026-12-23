# HIL: cancelling a finished job keeps its result

Date: 2026-12-23 · Area: `backend/hil/core.py` (`cancel`)

## Problem

`hil cancel JOB` (and the `hil_cancel` MCP tool) asked the farm to cancel the job and, if the
farm said yes, set the local job status to `cancelled`, whatever the job's state was. The mock
farm always says yes, and a real farm may too. Cancelling a job that had already finished
therefore overwrote `done` and its verdict:

- a passed build lost its pass, so `hil gate` blocked the change ("no result for build ...");
- the next `hil run` no longer found the result, resubmitted the same build and spent another
  job from `budget.jobs_per_session`;
- a failed job turned into `cancelled`, hiding the failure from `hil gate`'s message.

## Change

`cancel` returns early for a job whose local status is not pending (`submitted`, `queued`,
`running`): it does not call the farm, does not touch state, and answers
`{'status': 'already_finished', 'code': 0, 'job_status', 'verdict'}` with a summary saying
there is nothing to cancel and the result is kept. Pending jobs cancel as before.

## Trade-offs and assumptions

- Exit code 0: nothing failed, and the job's own verdict is still reported by `hil gate` and
  `hil status`. Code 5 ("not cancelled") was the alternative, but it reads as a farm problem.
- The guard uses the local state. A job the farm finished but the loop has not polled yet is
  still pending locally and is still cancelled on the farm; polling before cancelling would
  close that window but costs a farm call per cancel. Left as a follow-up.
- `already_finished` is a new status string. Callers that only check `code` are unaffected.
