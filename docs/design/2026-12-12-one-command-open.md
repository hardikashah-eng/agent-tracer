# One-command install and `agent-tracer open`

Date: 2026-12-12 · Status: proposed · Roadmap: Month 1, "pipx install agent-tracer and agent-tracer open, one process serving the built UI"

## Problem

Getting a first trace today takes a clone, a virtualenv, `pip install -r requirements.txt`,
`uvicorn` in one terminal and `npm install && npm run dev` in a second, and the trace store
lands in `./data/` of whatever directory you started in. The roadmap's success measure is
"install to first trace in under 2 minutes"; two terminals and Node are the main obstacles.

## Goal and competitive gap

agent-tracer's goal is to be the best tracing and analysis tool for developers on their
laptops. The laptop-first competitors are one command away:

- Arize Phoenix: `pip install arize-phoenix` then `phoenix serve` (https://pypi.org/project/arize-phoenix/).
- CodeBurn reads local agent logs from a single CLI (https://github.com/getagentseal/codeburn).
- Langfuse needs Docker Compose for self-hosting, which is the gap agent-tracer can win on a laptop.

## Goals

- `pipx install …` then `agent-tracer open`: one process, API + WebSocket + built UI, browser opens.
- Wheels contain the built UI, so end users never need Node.
- Safe defaults: bind to loopback (the API has no auth), traces in `~/.agent-tracer/`.
- Keep the existing two-terminal developer flow working unchanged.

## Non-goals

- Publishing to PyPI or tagging v2.0 (release work is the owner's call).
- Renaming the `backend` import package (see risks).
- Opening a log directory (`agent-tracer open ~/.claude/projects`); that lands with the
  coding-agent log importer as a follow-up once both PRs are merged.

## Design

```mermaid
flowchart LR
    subgraph build["pip / pipx build (setup.py build_py hook)"]
        fe["frontend/ sources"] -- "npm ci, npm run build<br/>(if Node present and dist stale)" --> dist["frontend/dist"]
        dist -- "copy" --> ui["backend/ui/ (package data)"]
    end
    subgraph run["agent-tracer open"]
        cli["backend/cli.py<br/>host/port/db checks"] -- "sets AGENT_TRACER_DB<br/>before import" --> uv["uvicorn backend.main:app"]
        uv --> api["/api, /ws"]
        uv --> static["StaticFiles(find_ui_dir())"]
        cli -. "waits for port, then webbrowser.open" .-> browser["browser"]
    end
    ui --> static
```

Components:

- `pyproject.toml`: project `agent-tracer` 2.0.0.dev0, runtime deps match `requirements.txt`,
  console script `agent-tracer = backend.cli:main`, package data `backend/ui/**`.
- `setup.py`: only a `build_py` hook that calls `tools/bundle_ui.py`. Without Node it builds
  an API-only wheel and says so (`AGENT_TRACER_SKIP_UI_BUILD=1` forces that).
- `tools/bundle_ui.py`: rebuilds only when `frontend/dist` is older than the sources, then
  copies it to `backend/ui/` (git-ignored).
- `backend/ui_assets.py`: `find_ui_dir()` returns the first of `AGENT_TRACER_UI_DIR`,
  the packaged `backend/ui`, the repo's `frontend/dist` that contains `index.html`.
- `backend/main.py`: serves that directory (previously hard-wired to `frontend/dist`);
  the no-UI message now says how to build it.
- `backend/cli.py`: `open` / `serve`, `--host`, `--port` (default 8000, else the next free
  of 20), `--db`, `--allow-remote`, `--no-browser`, `--version`. Refuses a non-loopback host
  without `--allow-remote`. `python -m backend open` is equivalent.

## Alternatives considered

- Hatch or a separate frontend build step in CI only: a git install (`pipx install git+…`)
  would ship no UI. The `build_py` hook makes source installs work when Node exists.
- Committing `frontend/dist`: 300 KB of churn on every UI change and merge conflicts.
- Serving the UI from a CDN: breaks offline and air-gapped use, which is a selling point.

## Testing

`tests/test_cli.py` (26 tests): loopback default and `--allow-remote`, per-user DB path,
`--db` and env precedence, port stepping and busy-port errors, browser opening only after
the port accepts connections, `--version`, UI directory precedence, the app serving
`/`, `/sidecar.html`, assets and `/api` from one process, the no-UI message, and the bundler
(fresh dist, stale dist runs npm, no npm, failing npm, sdist without frontend).
Manual: built the wheel with `pip wheel .` (UI included), installed it in a clean venv,
ran `agent-tracer serve --port 8765`, fetched `/` and `/api/sessions`.
Full suite: 150 passed on Python 3.13 and 3.10.

## Risks and follow-ups

- The import package is named `backend`, which can clash when installed with `pip` into a
  shared environment (pipx isolates it). Follow-up: move to `agent_tracer/` with a
  `backend` shim, in a PR of its own because it touches every import.
- The `agent-tracer` name on PyPI must be checked before the first publish.
- Wire `agent-tracer open PATH` to the log importers; add a `pip install .` smoke job to CI.
