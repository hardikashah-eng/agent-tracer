# Docker image for the agent-tracer server

Date: 2026-12-21 · Status: proposed · Backlog: TRC-09 "Docker image and Helm chart" (image part) · Roadmap: Feb, "Team cloud mode"

## Problem

agent-tracer runs from a checkout or, after TRC-03, from a wheel. Both need Python on the host,
and building the UI needs Node. On a cloud VM or a shared box, people expect `docker run`. There is
no Dockerfile, so every team that wants to host it writes its own, with its own mistakes: running
as root, keeping traces inside the container's writable layer, or publishing an unauthenticated
server on every interface.

## Item and goal

The repo goal is the best tracing and analysis tool for developers, on laptops or in the cloud.
TRC-09 asks for a Docker image and a Helm chart, verified by "image builds in CI; Helm install test
on kind". It depends on TRC-07 (login) and TRC-08 (Postgres) for the team use case. The image itself
works on main today as a single-user server, so this change ships that part alone and leaves the
chart for when login and Postgres land.

## Goals

- `docker build -t agent-tracer .` and `docker run -p 127.0.0.1:8000:8000 -v agent-tracer-data:/data agent-tracer`
  give the same server as `agent-tracer serve`, UI included.
- Traces persist on a volume across restarts and upgrades.
- Safe defaults: non-root user, loopback publishing in every example and in `compose.yaml`,
  external ingest off unless a token is set.
- CI builds the image and proves it works end to end, not just that it builds.
- Nothing on main changes behaviour: no edits to the server, CLI, README or existing workflows.

## Non-goals

- Helm chart, kind install test (follow-up, after TRC-07 and TRC-08).
- Publishing to a registry, signing, SBOM (release work; TRC-04 is the release workflow).
- Login, multi-user access, Postgres.
- Multi-architecture images.

## Design

```mermaid
flowchart LR
    subgraph ui["stage ui (node:22-bookworm-slim)"]
        npm["npm ci, npm run build"] --> dist["frontend/dist"]
    end
    subgraph wheel["stage wheel (python:3.12-slim)"]
        src["backend/, tools/, pyproject.toml, setup.py"] --> pw["pip wheel<br/>AGENT_TRACER_SKIP_UI_BUILD=1"]
        dist -- "COPY to backend/ui/" --> pw
        pw --> check["fail if the wheel lacks backend/ui/index.html"]
    end
    subgraph runtime["stage runtime (python:3.12-slim)"]
        whl["pip install the wheel"] --> run["USER tracer (10001)<br/>agent-tracer serve --host 0.0.0.0 --allow-remote"]
        run --> vol[("/data volume<br/>agent-tracer.sqlite3")]
    end
    check --> whl
```

- **Three stages.** Node builds the UI; a Python stage builds the wheel with the UI copied into
  `backend/ui/` and the setup.py hook told to skip its own npm step; the runtime installs only the
  wheel. The final image has no source tree, Node, npm or compiler.
- **Same packaging path as pip.** The image installs the same wheel `pip install` would build, so
  the console script, `--version` and the UI lookup (`backend/ui`) behave as they do for a pipx user.
  The wheel stage fails the build if the UI did not make it into the wheel.
- **Storage.** `AGENT_TRACER_HOME=/data`, `AGENT_TRACER_DB=/data/agent-tracer.sqlite3`, and `/data`
  is a `VOLUME` owned by the `tracer` user, so a new named volume is writable without extra steps.
  `cli.configure_environment` keeps an existing `AGENT_TRACER_DB`, so the CLI does not move it.
- **Binding.** The CLI refuses a non-loopback `--host` without `--allow-remote` because there is no
  login. Inside a container, `0.0.0.0` is required for Docker to forward the published port, so the
  image's `CMD` passes `--allow-remote`; the exposure decision moves to `docker run -p`, and every
  example and `compose.yaml` publish on `127.0.0.1`. The CLI guard itself is unchanged and still
  tested.
- **Health.** `HEALTHCHECK` runs Python's urllib against `GET /` on the container's loopback; `/`
  answers with or without a UI and needs no new endpoint (adding `/api/health` would touch
  `backend/main.py`, which several open pull requests edit).
- **`.dockerignore`** keeps `.git`, `.env`, local traces (`data/`, `*.sqlite3*`), `node_modules`,
  stale `backend/ui` and `frontend/dist`, docs, examples and tests out of the build context.
- **`compose.yaml`** for a laptop: loopback port, named volume, optional ingest token from the
  host environment, `restart: unless-stopped`.
- **CI** (`.github/workflows/docker.yml`): build with `--pull`; `--version`; start with a named
  volume and a throwaway ingest token; check uid is not 0; `tools/docker_smoke.py` checks the UI is
  served, records an external session with one event and reads it back; wait for `healthy`;
  `docker restart`; the smoke script checks the session came back marked `restored` with its event.
  Runs on pull requests and pushes that touch the server, UI, tools or packaging. Read-only token,
  no secrets, no push.

## Alternatives

- **Single stage from the source tree** (`COPY . .`, `pip install -r requirements.txt`, run
  uvicorn). Smaller Dockerfile, but ships sources and build tools, and diverges from how pip users
  run it (no console script, version reads as `+source`). Rejected.
- **Build the UI inside the wheel stage via setup.py's npm hook.** Needs Node in the Python stage
  and depends on file mtimes to decide freshness. Rejected for the explicit copy plus skip flag.
- **Distroless or Alpine runtime.** Smaller, but on Alpine's musl some native dependencies of
  `uvicorn[standard]` may have to build from source, and distroless has no shell for debugging. `python:3.12-slim` is the conservative choice; revisit with size numbers.
- **Default `CMD` bound to 127.0.0.1.** Safest on paper, but then a published port never answers and
  everyone overrides the command, usually with `--allow-remote` and no `-p` host restriction.
- **New `/api/health` route.** Cleaner probe target, but it would add a hunk to `backend/main.py`
  while several open pull requests change it; `/` is enough for liveness.

## Testing

- `tests/test_docker_image.py` (runs without Docker or FastAPI): parses the Dockerfile and checks
  the stage layout, the UI copy and wheel check, the non-root user, `/data` volume and env, that the
  `CMD` port matches `EXPOSE` and the health probe, and that the `CMD` passes the real
  `backend.cli.main` with the image's `AGENT_TRACER_DB` kept; checks the remote-bind guard still
  refuses without the flag; checks `.dockerignore` and `compose.yaml` (loopback only); checks the
  workflow uses only flags the smoke script has and never pushes; drives `tools/docker_smoke.py`
  against a stub HTTP server for success, missing restore, lost events, missing UI, a rejected
  token and a server that never answers.
- `.github/workflows/docker.yml` is the real build-and-run test.
- Not run in the authoring environment: the Docker build itself (no Docker daemon there) and the
  wheel build (the system setuptools is a distribution-patched build that fails `pip wheel`
  for unrelated reasons). `setup.py build_py` with `AGENT_TRACER_SKIP_UI_BUILD=1` and a stub
  `backend/ui/` was run and copies the UI files, which is the step the wheel stage depends on.

## Risks

- **Unauthenticated server reachable from the network** if someone publishes with `-p 8000:8000`.
  Mitigated by docs, compose and the Dockerfile header; removed properly by TRC-07.
- **Base image drift.** Tags, not digests, so a rebuild may pick up a new patch release. CI builds
  with `--pull` to surface breakage early. Pinning by digest with automated updates is a follow-up.
- **Bind-mounted host folders** owned by another uid make SQLite fail to open; documented with
  `chown 10001` or `--user`.
- **Health probe is fixed to port 8000**; documented.
- **Packaging changes in flight** (TRC-03, PR #46; version story, PR #37) could change how the wheel
  is built. The wheel stage checks the UI is inside, so a regression fails CI instead of shipping a
  UI-less image.

## Trade-offs and assumptions

- Chose a working single-user image now over waiting for team mode; the chart waits.
- Chose `--allow-remote` in the image's `CMD` with loopback publishing everywhere, over a loopback
  `CMD` that would not work through `-p`.
- Chose `GET /` as the probe over a new health route, to stay out of `backend/main.py`.
- Chose Python 3.12 slim (inside the supported 3.10 to 3.13 range) and Node 22 (what CI uses).
- Assumed uid 10001 is free in the base image and unlikely to collide with host users; it is a build
  argument.
- Assumed the frontend build needs nothing outside `frontend/` (true for `vite.config.js` today).
- The CI ingest token is a fixed throwaway string scoped to the job's container.

## Follow-ups

- Helm chart with a kind install test, once TRC-07 and TRC-08 merge (rest of TRC-09).
- Publish to GHCR from the release workflow (TRC-04), with cosign signing and an SBOM.
- Pin base images by digest and let Dependabot update them.
- `linux/arm64` build for Apple-silicon laptops and Graviton.
- Point the health probe at a cheap `/api/health` once `backend/main.py` settles.
- Link `docs/DOCKER.md` from the README and getting-started guide (left out to avoid conflicts with
  open pull requests that edit them).
