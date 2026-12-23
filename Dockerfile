# syntax=docker/dockerfile:1
#
# agent-tracer server image: API, WebSocket and the built UI in one process.
#
#   docker build -t agent-tracer .
#   docker run --rm -p 127.0.0.1:8000:8000 -v agent-tracer-data:/data agent-tracer
#
# The server has no authentication yet (TRC-07), so publish the port on 127.0.0.1
# or put the container behind an authenticating proxy. See docs/DOCKER.md.

ARG NODE_IMAGE=node:22-bookworm-slim
ARG PYTHON_IMAGE=python:3.12-slim-bookworm

# 1. Build the React UI.
FROM ${NODE_IMAGE} AS ui
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

# 2. Build the wheel with the UI bundled in (no Node needed in this stage).
FROM ${PYTHON_IMAGE} AS wheel
WORKDIR /src
COPY pyproject.toml setup.py README.md ./
COPY tools/ tools/
COPY backend/ backend/
COPY --from=ui /src/frontend/dist/ backend/ui/
ENV AGENT_TRACER_SKIP_UI_BUILD=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1
RUN python -m pip wheel --no-deps --wheel-dir /dist . \
 && python -c "import pathlib, sys, zipfile; whl = next(pathlib.Path('/dist').glob('*.whl')); names = zipfile.ZipFile(whl).namelist(); sys.exit(0 if 'backend/ui/index.html' in names else 'the wheel has no backend/ui/index.html')"

# 3. Runtime: the installed wheel only, as a non-root user, traces on /data.
FROM ${PYTHON_IMAGE} AS runtime
ARG TRACER_UID=10001
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1 \
    AGENT_TRACER_HOME=/data \
    AGENT_TRACER_DB=/data/agent-tracer.sqlite3
COPY --from=wheel /dist/ /tmp/dist/
RUN python -m pip install /tmp/dist/*.whl \
 && rm -rf /tmp/dist \
 && useradd --system --uid "${TRACER_UID}" --user-group --home-dir /data --no-create-home --shell /usr/sbin/nologin tracer \
 && mkdir -p /data \
 && chown tracer:tracer /data
USER tracer
WORKDIR /data
VOLUME ["/data"]
EXPOSE 8000
# The probe asks the server itself on the container's loopback; it stays on port 8000 unless you
# change both the CMD's --port and this line.
HEALTHCHECK --interval=10s --timeout=5s --start-period=20s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/', timeout=4).close()"]
ENTRYPOINT ["agent-tracer"]
# 0.0.0.0 inside the container is what makes the published port reachable at all; who can reach
# it is decided by `docker run -p`. --allow-remote acknowledges that the server has no login.
CMD ["serve", "--host", "0.0.0.0", "--port", "8000", "--allow-remote"]
