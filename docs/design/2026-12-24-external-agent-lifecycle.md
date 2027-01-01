# External agent example finishes its session

## Problem

`examples/external_agent.py` is the README's and GETTING_STARTED's demo of the external
ingestion API. It emitted `llm.before` for `planner` with no `llm.after`, and never emitted
`agent.completed` or `agent.failed`. The tracer only leaves "running" on a terminal
`agent.*` event, so every demo session stayed "running" forever with one model call left in
`pending_calls`. The example also ran at import time and hard-coded the server URL.

## Change

- The run lives in `emit_run(client, pause)`. It pairs `llm.before`/`llm.after` and
  `tool.before`/`tool.after` by explicit call ids and ends with `agent.completed`.
- If an emit raises mid-run it makes a best-effort `agent.failed` emit and re-raises, so a
  half-sent run is not left "running" when the server is still reachable.
- `main()` reads the server from `AGENT_TRACER_URL` (default `http://127.0.0.1:8000`), the
  variable `backend.instrument` and the HIL recorder already use; it runs only under
  `__main__`, so the module can be imported and tested.

## Trade-offs

- The run still ends `completed` even though the simulated pytest run failed: the agent's
  task was to investigate, and it did. `error.detected` still records the test failure.
- Fixed call ids (`planner-1`, `pytest-1`) are per session, as in `investigation_demo.py`.
- The sidecar URL still points at the Vite dev server on `localhost:5173`; no environment
  variable for the UI address is documented, so none was invented.
