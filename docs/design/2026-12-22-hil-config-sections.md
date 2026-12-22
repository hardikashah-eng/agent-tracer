# HIL config: reject non-object sections at load time

Date: 2026-12-22 · Status: proposed

## Problem

`backend/hil/config.py:load_project` merges `.hil.json` over `DEFAULTS` and
checks only `perf_manifest`. The readers of the object sections assume a dict:

| Section | Reader |
|---|---|
| `build` | `core._build`: `(config.get('build') or {}).get(...)` |
| `runner` | `runners.make_runner`: `(config.get('runner') or {}).get(...)` |
| `budget` | `core.run`, `core.status`: `(config.get('budget') or {}).get('jobs_per_session')` |
| `tracer` | `recorder.Recorder`: `(config.get('tracer') or {}).get(...)` |

A truthy scalar (`"budget": 4`, `"runner": "http"`, `"tracer": "http://…"`)
raises `AttributeError` in `hil run` / `hil_run` / `hil status`. The CLI does
not catch it, so the user gets a traceback and exit 1, which the CLI documents
as "the change failed on HIL". A string `jobs_per_session` (`"4"`) raises
`TypeError` on the `>=` comparison the same way.

## Change

`load_project` calls a new `check_sections(config, path)` just before it
returns. It raises `HilError(code 2)` when one of the four sections is neither
an object nor `null`, or when `budget.jobs_per_session` is not `null` or a
non-negative number (bools rejected). The message names the file and section.

`null` stays valid for every section because every reader already maps it to
`{}`, and `jobs_per_session: null` means "no limit".

## Trade-offs

- Validation runs on every `load_project`, so the Stop hook now reports "HIL
  gate could not run" and lets the agent finish on a malformed section, the
  same as it already does for invalid JSON. Before, `gate` never read these
  sections, so the Stop hook still blocked. The PreToolUse hook still blocks
  pushes (it returns 2 on any `HilError`).
- `jobs_per_session` accepts floats (`2.0`) since the comparison works; only
  types that crash, bools, and negatives are rejected.
- No full schema: unknown keys and the types of scalar settings (`retries`,
  `poll_seconds`) are left alone to keep the change small.

## Interaction with open PRs

PR #113 replaces `config = {**DEFAULTS, **user}` with `merge_defaults` and adds
an "expected a JSON object" check. With `merge_defaults`, `"budget": 4` still
replaces the default dict, so this check is still needed. The new call sits two
unchanged lines below #113's hunk; `git merge-tree` reports no conflict.
