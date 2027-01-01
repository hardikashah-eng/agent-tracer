# HIL hooks honour `AGENT_HIL_CONFIG`

Date: 2026-12-22

## Problem

`backend/hil/config.py` documents two ways to configure the HIL loop: a
`.hil.json` in the project, or the path in `AGENT_HIL_CONFIG`. `load_project`
and the `hil` CLI honour both. The Claude Code hooks in `backend/hil/hook.py`
did not: `run()` returned `(0, '')` whenever no `.hil.json` sat at or above the
event's `cwd`, before it ever called `load_project`. A project configured only
through `AGENT_HIL_CONFIG` therefore had no gate at all. The agent could finish
and `git push` / `gh pr create` a change that needed HIL, with no reminder and
no block, while `hil check` in the same shell said HIL was required.

## Change

- `run()` skips the gate only when `AGENT_HIL_CONFIG` is unset (or empty) and no
  `.hil.json` exists at or above the cwd.
- `run()` takes an optional `env` mapping (default `os.environ`) and passes it to
  `load_project`, so the decision to gate and the config that is loaded come from
  the same environment and tests can inject it.
- The redundant "`.hil.json` in cwd" check is dropped: `_has_config_above`
  already includes the start directory.

## Behaviour

| Setup | Before | After |
|---|---|---|
| `.hil.json` at/above cwd | gated | gated (unchanged) |
| neither `.hil.json` nor env | never blocked | never blocked (unchanged) |
| `AGENT_HIL_CONFIG` → valid config | never blocked | gated |
| `AGENT_HIL_CONFIG` → missing/invalid file | never blocked | push blocked ("could not run"), stop allowed with a message |
| `AGENT_HIL_CONFIG=""` | never blocked | never blocked |

## Trade-offs

- A dangling `AGENT_HIL_CONFIG` now blocks pushes. That is the existing
  fail-closed behaviour for an invalid `.hil.json`; an explicit env setting is
  treated as "this project uses HIL". Finishing is never blocked by a config
  error, so a typo cannot trap the agent.
- A relative `AGENT_HIL_CONFIG` still resolves against the hook process's cwd,
  not the event's `cwd` (see follow-ups). Claude Code runs hooks from the
  project directory, so this matches in the usual setup.

## Follow-ups

- `load_project` resolves a relative `AGENT_HIL_CONFIG` against the process cwd
  instead of its `cwd` argument. Left out here because open PRs #113 and #114
  edit `config.py`.
