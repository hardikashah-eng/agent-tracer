# Write the HIL calibration ledger atomically

Date: 2026-12-22. Status: proposed.

## Problem

`backend/hil/core.py` rewrote the calibration ledger (`.hil/calibration.json` by default) in two
places with `Path.write_text`:

- `_finish`, after each HIL result, when the outcomes or confirmed remedies changed the ledger;
- `suggest(..., applied=...)`, when the agent records the remedy it applied.

`write_text` opens the file in `w` mode, which truncates it before any byte is written. If the
process dies or the write fails between the truncation and the last byte (full disk, SIGKILL from a
hook or MCP client timeout, a crash), the ledger is left empty or cut off. `_inputs` reads it on
every `hil check`, `run`, `wait`, `suggest` and `gate` path, so every later command then fails to
parse it — on main as an uncaught `JSONDecodeError`; with open PR #132 as a configuration error
(exit 2). Either way the learned calibration is lost and the loop is stuck until someone deletes or
repairs the file by hand.

`State.save` in `config.py` already avoids this with a temp file and `Path.replace`; the ledger did not.

## Change

One helper, `_write_calibration(path, calibration)`, used by both writers:

1. create the parent directory (as before);
2. write the JSON to `calibration.json.tmp` beside the ledger;
3. `Path.replace` it over the ledger (`os.replace`: atomic on POSIX and Windows within one filesystem);
4. on any failure, remove the temp file and re-raise, so the old ledger stays as it was.

The helper sits between `summarize` and `_latest_profile_diff` so that it stays clear of the hunks
open PRs #52, #112, #127, #128 and #132 change in `core.py`.

## Tests

`tests/test_hil_calibration_atomic.py` (no FastAPI import) makes ledger writes stop half-way with
`ENOSPC` and checks, for both writers, that the previous ledger is byte-for-byte unchanged, no temp
file is left, and the next command still reads the ledger. A third test checks that a normal write
still lands. The two failure tests fail on main.

## Trade-offs and limits

- No `fsync`: this protects against a process dying mid-write, not against power loss before the
  page cache is flushed. Same guarantee as `State.save`; adding `fsync` costs latency on every result.
- A fixed temp name (`calibration.json.tmp`): two HIL processes writing at once can still interleave
  (the last `replace` wins and one update is lost). That lost-update race existed before and needs a
  lock; out of scope here.
- A failed write still raises (the command fails); it does not silently drop the calibration update.
