# Trace MCP: a bad request no longer stops the server

## Problem

`python -m backend.trace_mcp` serves one agent over stdio for a whole session. Before this change,
`handle()` turned only `ToolError` into an error answer and `serve()` caught only JSON parse errors.
Any other exception left the loop and ended the process. A client that sent a wrong argument type,
such as `{"kind": 5}` to `get_events` or `{"metadata_contains": 5}` to `list_sessions`, or a
`params` value that is not an object, stopped the server. Every later request in that session went
unanswered, and the agent lost its trace tools until the client restarted the server.

## Change

- `_str()` checks string arguments (`status`, `metadata_contains`, `kind`, `name`, `query`,
  `session_id`) the same way `_int()` checks integers. A wrong type is a `ToolError`, answered as
  `isError: true` with a message that names the argument.
- `handle()` answers JSON-RPC `-32602` when `params` is present but not an object.
- `tools/call` turns any other exception from a handler into an `isError` answer naming the tool and
  the exception type, so a malformed stored trace does not stop the server either.
- `serve()` answers `-32603` if `handle()` itself raises, and goes on to the next line.

## Trade-offs and assumptions

- Missing and `null` string arguments keep their old meaning (no filter, or the default glob). Only a
  present value of the wrong type is now an error.
- The catch-all reports the exception's type and message to the client. The server is read-only and
  local, and the message helps the agent narrow its query; it can name a field of a stored trace.
- No change to the tool list, answers to valid calls, or the read-only database access.
