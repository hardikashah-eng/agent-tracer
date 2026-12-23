# HIL config: merge dict-valued defaults key by key

Date: 2026-12-22 · Status: proposed

## Problem

`backend/hil/config.py::load_project` built the config with `{**DEFAULTS, **user}`,
a one-level overlay. Any section the user wrote replaced the whole default
section. A partial `"budget": {}` (or `"budget": {"note": "..."}`) therefore
dropped the default `jobs_per_session: 4`, and `core.run` reads a missing cap as
"no limit", so an agent could keep submitting rig jobs. The same overlay
dropped `runner.type` from a partial `"runner"` section (harmless today only
because `make_runner` also falls back to `mock`), and it handed every
`Project` the same nested dict objects as `DEFAULTS`, so a caller that changed
`project.config['budget']` changed the defaults for every later load in that
process (the MCP server is long-running).

## Change

- New `merge_defaults(defaults, user)`: deep-copies the defaults, then for each
  user key merges recursively when both sides are dicts and otherwise takes a
  deep copy of the user's value.
- `load_project` uses it, and rejects a `.hil.json` whose top level is not a
  JSON object with `HilError` code 2 (it used to raise a bare `TypeError`).

## Behaviour kept

- An explicit value always wins, including `null`: `"budget": {"jobs_per_session": null}`
  is still the documented way to run without a cap, and `"budget": null` still
  replaces the section.
- Non-dict defaults (`retries`, `poll_seconds`, ...) behave exactly as before.

## Trade-offs

- Users can no longer delete a default sub-key by omitting it; they must set it
  to `null`. That is the point of the fix, since omission was the silent way to
  lose the rig cap.
- Lists are not merged; a user list replaces the default (no list-valued
  defaults exist today).
