# HIL MCP: a bad request no longer stops the server

## Problem

`python -m backend.hil.mcp_server` serves one agent over stdio for a whole session. Before this
change, `handle()` turned only `HilError` into an error answer and `main()` caught only JSON parse
errors. Any other exception left the loop and ended the process, and every later request in that
session went unanswered. Requests that did this:

- `hil_cancel` with no `job` (`KeyError`), or with a non-string `job` (`TypeError: unhashable`).
- `hil_wait` or `hil_status` with a list or object as `job`.
- `hil_wait` with a string `timeout_minutes`.
- `arguments` or `params` that is not an object, or a JSON line that is not an object (`AttributeError`).

Two more inputs did not crash but did the wrong thing: `hil_wait` with `timeout_minutes` of `NaN`
(Python's `json` accepts the literal) never reaches its deadline and polls forever while a job is
pending, and `hil_run` with `"background": "false"` ran in background mode because the string is truthy.

## Change

Same shape as the trace MCP fix in PR #55, written separately for the HIL server:

- `_str()`, `_bool()` and `_minutes()` check tool arguments. A missing required `job`, a wrong
  type, or a negative or non-finite `timeout_minutes` is a `HilError` with code 2 (configuration or
  input error), answered as `isError: true` with a message that names the argument.
- `call_tool()` rejects `arguments` that is not an object.
- `handle()` answers JSON-RPC `-32600` for a message that is not an object and `-32602` when
  `params` is present but not an object.
- `tools/call` turns any other exception into an `isError` answer, code 2, naming the tool and
  the exception type, so a damaged `.hil/state.json` does not stop the server either.
- `main()` answers `-32603` if `handle()` itself raises, and goes on to the next line.

## Trade-offs and assumptions

- Missing and `null` arguments keep their old defaults. Only a present value of the wrong type is
  now an error. A client that sent `0`/`1` for a boolean, which the schema never allowed, now gets
  an error instead of a truthiness guess.
- Unexpected failures reuse exit code 2 rather than a new code, so the documented code table stays
  as it is. The message includes the exception text, which can name a path or a field of the local
  state file; the server is local and the text helps the agent act.
- No change to the tool list, the answers to valid calls, or the CLI.
