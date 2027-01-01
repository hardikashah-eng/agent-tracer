# `agent-tracer open/serve --port`: reject ports outside 1-65535

Date: 2026-12-23. Status: implemented in `backend/cli.py` (`choose_port`).

## Problem

`--port` is parsed with `type=int` and handed to `port_free`, which tries `socket.bind`.

- `--port 70000` or `--port -1`: `bind()` raises `OverflowError`, which is not an `OSError`, so it escapes
  `port_free` and `main()` and the user gets a Python traceback instead of a usage message.
- `--port 0`: `bind()` succeeds (the OS picks a free port), so `choose_port` returns 0. The launcher then
  prints `agent-tracer ... on http://localhost:0/`, `open` points the browser at `:0`, and uvicorn listens
  on a random port that is never shown. The UI looks dead.

## Change

`choose_port` checks an explicit `--port` against 1-65535 before asking whether it is free, and exits with
`agent-tracer: --port must be between 1 and 65535 (got N)`, like its other port errors.

The check lives in `choose_port`, not as an argparse `type=`, because open PRs edit the lines next to the
`--port` argument; `choose_port` is the single place an explicit port is accepted.

## Trade-offs and assumptions

- Port 0 ("any free port") is refused rather than resolved to the real port. Resolving would need the
  launcher to bind and hand the socket to uvicorn (or read the port back from uvicorn), which is a bigger
  change; the default search from 8000 already covers "just pick a free one".
- Exit code stays 1 (`SystemExit(message)`), matching the existing "port in use" error, not argparse's 2.
- Privileged ports (1-1023) are still allowed; binding them fails with `OSError`, which `port_free` already
  reports as "in use". That message is imperfect for a permission error but is out of scope here.
