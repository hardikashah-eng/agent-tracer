# Run agent-tracer in Docker

One image serves the API, the WebSocket and the built UI, the same process as `agent-tracer serve`.
Use it on a laptop without installing Python or Node, or on a cloud VM.

> **The server has no login yet** (TRC-07 adds token and OIDC sign-in). Publish the port on
> `127.0.0.1` as shown below. To share it with others, put an authenticating reverse proxy in
> front; do not publish it on `0.0.0.0` on an open network.

## Build and run

```bash
docker build -t agent-tracer .
docker run --rm -p 127.0.0.1:8000:8000 -v agent-tracer-data:/data agent-tracer
```

Open http://localhost:8000.

Or with Compose, which does the same and restarts the container with Docker:

```bash
docker compose up -d
docker compose logs -f agent-tracer
```

## What the image does

| | |
| --- | --- |
| Process | `agent-tracer serve --host 0.0.0.0 --port 8000 --allow-remote` |
| User | `tracer`, uid 10001, not root |
| Traces | SQLite at `/data/agent-tracer.sqlite3` (`AGENT_TRACER_DB`); `/data` is a volume |
| Port | 8000 |
| Health check | `GET /` on the container's loopback every 10 seconds |
| Contents | the installed wheel with the UI inside; no source tree, Node or compiler |

`--host 0.0.0.0` inside the container is what lets Docker forward the published port at all.
Who can reach it is decided by `-p`: `-p 127.0.0.1:8000:8000` keeps it on your machine.

## Settings

Pass any agent-tracer environment variable with `-e`:

| Variable | Effect |
| --- | --- |
| `AGENT_TRACER_INGEST_TOKEN` | Lets external agents send traces with the `X-Tracer-Token` header. Unset means ingest is off. Use a long random value. |
| `AGENT_TRACER_RETENTION_HOURS` | Deletes finished traces older than this many hours ([details](INVESTIGATION.md)). |
| `AGENT_TRACER_REDACT` | Secret redaction mode ([details](REDACTION.md)). |
| `AGENT_TRACER_PRICES` | Price table for cost views ([details](USAGE_COST.md)); mount the file and point at it. |

Example, sending traces from an agent on the same machine:

```bash
export AGENT_TRACER_INGEST_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')"
docker run --rm -p 127.0.0.1:8000:8000 -v agent-tracer-data:/data \
  -e AGENT_TRACER_INGEST_TOKEN agent-tracer
```

Then point the agent's telemetry client at `http://127.0.0.1:8000` with the same token
(see [getting started](GETTING_STARTED.md)).

Other options of `agent-tracer` go after the image name, for example
`docker run … agent-tracer --version`. Arguments after the image name replace the whole default
command, so a custom `serve` needs `--host 0.0.0.0 --allow-remote` again. If you change `--port`,
the health check still probes 8000, so keep 8000 or rebuild with the probe changed too.

## Keeping traces

Traces live in the `agent-tracer-data` volume and survive `docker rm`, restarts and image upgrades.
A session that was running when the container stopped is shown as `interrupted` afterwards.

To keep traces in a folder on the host instead, the folder must be writable by uid 10001:

```bash
mkdir -p ~/agent-tracer-data && sudo chown 10001:10001 ~/agent-tracer-data
docker run --rm -p 127.0.0.1:8000:8000 -v ~/agent-tracer-data:/data agent-tracer
```

or run as yourself with `--user "$(id -u):$(id -g)"` and a folder you own.

Back up by copying `agent-tracer.sqlite3` while the container is stopped, or with
`sqlite3 agent-tracer.sqlite3 ".backup backup.sqlite3"` while it runs.

## Build options

| Build argument | Default |
| --- | --- |
| `PYTHON_IMAGE` | `python:3.12-slim-bookworm` |
| `NODE_IMAGE` | `node:22-bookworm-slim` (build stage only) |
| `TRACER_UID` | `10001` |

```bash
docker build --build-arg TRACER_UID="$(id -u)" -t agent-tracer .
```

## CI

`.github/workflows/docker.yml` builds the image on pull requests that touch the server, UI or
packaging, then checks that the UI is served, records an external trace and reads it back, checks
the process is not root, waits for the health check, restarts the container and checks the trace
is still there. `tools/docker_smoke.py` does the HTTP part and can be pointed at any running
server:

```bash
python3 tools/docker_smoke.py --url http://127.0.0.1:8000 --token "$AGENT_TRACER_INGEST_TOKEN"
```

Nothing is pushed to a registry yet.

## Not yet

- A Helm chart and a published image (rest of TRC-09).
- Login (TRC-07) and Postgres for team mode (TRC-08); until then the image is single-user.
- Multi-architecture builds (arm64); the image builds for the machine that builds it.
