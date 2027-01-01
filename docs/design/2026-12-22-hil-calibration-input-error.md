# HIL: a corrupt calibration ledger is an input error, not a gate crash

Date: 2026-12-22 · Status: proposed · Scope: `backend/hil/core.py` (`_inputs`)

## Problem

`_inputs()` read the manifest and profile inside a `try` that maps `OSError`/`ValueError` to
`HilError(..., 2)`, but read the calibration ledger (`.hil/calibration.json` by default) outside it.
The ledger is rewritten with a plain `write_text` after every HIL result, so an interrupted write can
leave it truncated. Every entry point (`check`, `gate`, `run`, `wait`, `suggest`) then raised
`json.JSONDecodeError`:

- `python -m backend.hil gate` printed a traceback and exited **1**, which the CLI documents as
  "the change failed on HIL", and `--json` printed no JSON at all.
- The `pretool` hook crashed with exit 1. Claude Code treats any exit other than 2 as a non-blocking
  hook error, so `git push` / `gh pr create` went ahead: the push gate failed **open**.
- The MCP server let the `ValueError` escape `handle()`; `main()` answered it as a JSON-RPC
  "Parse error" with `id: null`, so the client's `hil_gate` call never got a reply.

A ledger that parses but is not a JSON object (e.g. a list) failed later with `AttributeError`.

## Decision

Read the ledger inside its own `try` and raise `HilError(..., 2)` for a read or parse failure or a
non-object value. Every caller already handles `HilError`: the CLI exits 2 with the message, the
`pretool` hook blocks the push ("HIL gate could not run, push blocked"), the `stop` hook reports it
without blocking, and the MCP server returns `isError: true` for the right request id.

## Alternatives considered

- **Treat a corrupt ledger as missing (`None`) and carry on.** Keeps the loop moving, but silently
  drops learned pattern weights, changing impact scores and the HIL plan without telling anyone.
  Rejected for a safety gate; the user can delete the file deliberately.
- **Catch-all in `__main__`, hook and MCP server.** Broader, but hides programming errors as input
  errors and touches three files instead of one.

## Follow-ups

- `State.load()` (`.hil/state.json`) has the same unguarded `json.loads`; it is written atomically
  (`tmp.replace`), so it is less likely to be truncated. Left out to stay clear of open PRs' hunks in
  `backend/hil/config.py`.
- Write the calibration ledger atomically (temp file + replace), as `State.save` does.
