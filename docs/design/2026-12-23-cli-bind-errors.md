# `agent-tracer open/serve`: report the real bind error, not "port in use"

Date: 2026-12-23. Status: implemented in `backend/cli.py` (`port_free`).

## Problem

`port_free` tried `socket.bind((host, port))` and returned False ("taken") for any `OSError`.
Only one of those errors means the port is taken (`EADDRINUSE`). The others were mislabelled:

- `--host tracer-box.invalid --allow-remote` (typo, or DNS not ready): `socket.gaierror` on every
  port, so the default search tried 8000-8019 and said `no free port in 8000-8019; use --port`.
- `--host 192.0.2.55 --allow-remote` (an address this machine does not have): `EADDRNOTAVAIL`,
  same "no free port" message.
- `--port 80` as a normal user: `EACCES`, reported as `port 80 on 127.0.0.1 is in use`.

Each message sends the user to look for a busy port that does not exist.

## Change

`port_free` still returns True/False for free/taken, so `choose_port` and its callers are unchanged.
It returns False only for "port taken" errors (`EADDRINUSE`; on Windows also `WSAEADDRINUSE` and
`WSAEACCES`, which Windows uses for ports held exclusively or inside a reserved range). Any other
bind error exits at once with the real reason:

- `agent-tracer: cannot resolve --host H: <resolver message>`
- `agent-tracer: cannot bind H port P: <strerror> (<hint>)`, with a hint for `EACCES` (low ports need
  administrator rights) and `EADDRNOTAVAIL` (is H an address of this machine?).

`choose_port` is not edited: open PR #154 changes its lines, so the fix stays inside `port_free`.

## Trade-offs and assumptions

- `port_free` raises `SystemExit` itself instead of returning a reason. That keeps the `free(host, port)
  -> bool` contract that `choose_port` and tests inject, at the cost of a helper that can exit. It is only
  called from the launcher.
- On POSIX, `EACCES` is treated as fatal, not "try the next port": in 8000-8019 it does not occur for an
  ordinary user, and for an explicit low `--port` the permission is the real answer. On Windows, `WSAEACCES`
  stays "taken" so the default search can step past reserved ports.
- Errors are told apart by `errno`; an `OSError` without one (none seen in practice) is reported as a bind
  error with its text, not as "in use".
