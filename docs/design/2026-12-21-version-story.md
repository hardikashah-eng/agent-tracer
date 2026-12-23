# One version story (TRC-02)

Date: 2026-12-21 · Backlog: TRC-02 (P0, about 1 day, milestone "Adoptable 2.0 beta")

## Problem

A new reader could not tell which agent-tracer they had or what it contained. On `main` before this change:

| Surface | Said |
|---|---|
| `pyproject.toml` `[project] version` | `2.0.0.dev0` |
| `agent-tracer --version` | `2.0.0.dev0` installed, `2.0.0.dev0+source` from a checkout (a second hard-coded copy) |
| API (`FastAPI(version=...)`, OpenAPI) | `1.1.0` |
| UI footer | `Agent Tracer v1.1` |
| `frontend/package.json` | `1.1.0` |
| MCP `serverInfo` (trace MCP, HIL MCP) | `1.0.0` |
| README section headings | v0.3 … v1.6 |
| Git tags, CHANGELOG | none |

Five numbers, no tags, and headings that read like release notes for releases that were never cut.

## Goal

Backlog verification: the version is read from one place; a CHANGELOG lists releases.
Backlog validation: a new reader can tell which version they have and what it has.

### Goals
- One source of truth, read at runtime by every surface that shows a version.
- A test that fails when any surface disagrees.
- `CHANGELOG.md` (Keep a Changelog) with Unreleased and the past releases reconstructed from git, each
  citing its commit and pull request.
- README headings name features; one line points to the CHANGELOG.

### Non-goals
- Cutting 2.0.0, tagging, or publishing (TRC-03, TRC-04).
- Back-filling tags for 0.5 … 1.6. They were never released artifacts; tagging them now would suggest
  otherwise.
- Changing schema versions (Evidence Pack `schema_version`, MCP `protocolVersion`): those version
  formats, not the package.

## Design

**Source of truth: `pyproject.toml` `[project] version`.** The build already uses static metadata there
(`setup.py` only bundles the UI), so it is what a wheel's metadata will say. `backend/version.py` exposes
`__version__`:

1. In a source checkout, read `pyproject.toml` next to the `backend` package (with `tomllib`, or a small
   `[project]`-table reader on Python 3.10). It is accepted only if `name = "agent-tracer"`, so a stray
   `pyproject.toml` in `site-packages` is never read.
2. Otherwise, `importlib.metadata.version("agent-tracer")` — the installed wheel.
3. Otherwise `0+unknown`.

Checkout first, metadata second, because an editable install's metadata is frozen at install time and
goes stale when `pyproject.toml` is bumped.

**Readers.**
- `agent-tracer --version` and the startup banner: `backend.cli.version()` returns `__version__`.
- API: `FastAPI(version=__version__)` (OpenAPI `info.version`) and a new `GET /api/version` →
  `{"name": "agent-tracer", "version": ...}`.
- UI: the footer renders `<AppVersion/>`, which fetches `/api/version` (`frontend/src/version.js`). The
  UI is always served by, or proxied to, the backend it describes, so it shows the server's version
  rather than a number frozen at build time. If the request fails, the footer says "Agent Tracer".
- MCP servers: `serverInfo.version` in `backend/trace_mcp.py` and `backend/hil/mcp_server.py`.
- `frontend/package.json` and `package-lock.json` keep a version because npm requires one; it is the
  SemVer spelling of the Python version (`backend.version.to_semver`: `2.0.0.dev0` → `2.0.0-dev.0`) and a
  test keeps it equal.

**CHANGELOG.** Each historical entry is a version the README named, dated by its pull request's merge
and linked to that merge commit. Where the code never carried the number (README v1.2 … v1.6), or several
README milestones landed in one commit (v0.7 … v0.9 in 626bcaa; v0.3, v0.4 in 4ec06ce), the entry says so.
Unreleased covers everything after 1.6, including the Evidence Pack schema (PR #34), and says it becomes
2.0.0. Open pull requests are not listed until they merge.

## Alternatives considered

- **Version in `backend/__init__.py`, `dynamic = ["version"]` in pyproject.** Also one place, but it moves
  metadata out of pyproject, which the build and future release tooling (TRC-03/04) read, and imports the
  package at build time.
- **`setuptools-scm` (version from git tags).** No tags exist yet and installing new build tools was out
  of scope; a fit for TRC-04 once tags are cut by the release workflow.
- **Stamp the UI at build time (Vite `define`).** Works offline but can drift from the server it talks
  to (an old bundle served by a newer backend); the runtime fetch cannot.

## Testing

`tests/test_version.py`:
- runtime version equals the string in `pyproject.toml`;
- `agent-tracer --version` prints it; both MCP `initialize` answers report it;
- `GET /api/version`, `app.version` and OpenAPI `info.version` report it (skipped without FastAPI/httpx);
- the UI has no hard-coded "Agent Tracer vX.Y", renders `<AppVersion/>`, reads `/api/version`; npm
  metadata equals `to_semver(version)`;
- the CHANGELOG starts with Unreleased, lists past releases newest first without duplicates, and a dev
  version's release number appears under Unreleased (a final version must have its own section);
- README headings carry no `vX.Y`;
- the Python 3.10 reader, other projects' `pyproject.toml`, a missing file, and the metadata fallback;
- `to_semver` cases.

`frontend/src/version.test.js` (node `--test`): fetch success, failure and bad payloads; label text.

## Risks

- A future surface (for example the Evidence Pack `generator.version`, or the OTLP export's scope
  version) hard-codes a number again. Mitigation: import `backend.version.__version__`; add the surface
  to `tests/test_version.py`.
- Older UI bundles cached by a browser show the new server's version: intended, the footer describes
  the server.
- History is reconstructed by reading git, not from release records; an entry may be incomplete. Each
  cites its commit so it can be checked.

## Follow-ups

- **TRC-03 (PyPI wheel):** build and install the wheel in CI and assert `agent-tracer --version` from
  outside the checkout (exercises the metadata path); move `[Unreleased]` to `[2.0.0b1]` when the beta is
  cut.
- **TRC-04 (release workflow):** tag `vX.Y.Z` from `pyproject.toml`, fail if the tag, `pyproject.toml`
  and the CHANGELOG heading disagree, and publish the CHANGELOG section as the release notes. Consider
  `setuptools-scm` once tags exist.
- Point the OTLP export scope version (`backend/otlp_export.py`, left alone while PR #31 is open) and the
  Evidence Pack recorder's `generator.version` (PR #35) at `__version__`.
- `docs/INVESTIGATION.md` headings still carry v0.7 … v0.9.
