# Changelog

What changed in agent-tracer, newest first. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); version numbers are meant to follow
[Semantic Versioning](https://semver.org/) from 2.0.0 on.

**Which version do I have?** `agent-tracer --version`, `GET /api/version` and the UI footer all print
`[project] version` from `pyproject.toml` (read by `backend/version.py`).

**How the history below was reconstructed.** The repository has no git tags and no published packages.
Until 2.0.0, a "release" was a version label in the README and, for some of them, a version string in
the code (`FastAPI(version=...)` in `backend/main.py` and `frontend/package.json`). Each entry cites the
commit that introduced it and the merge of its pull request, with the merge date. Where the code was not
bumped, the entry says so. No dates or versions are invented: an entry without a code version says
"README label only".

## [Unreleased]

Becomes **2.0.0** (backlog milestone "Adoptable 2.0 beta"). `pyproject.toml` has said `2.0.0.dev0`
since 70b015e (PR #21, merged 2026-12-13). Covers everything merged after 1.6.

### Added
- **One version story**: `backend/version.py` reads `[project] version` from `pyproject.toml` (or the
  installed package's metadata in a wheel); `agent-tracer --version`, `GET /api/version`, the OpenAPI
  document, the UI footer and both MCP servers' `serverInfo` report it; this CHANGELOG.
- **Evidence Pack schema v0**: a pinned JSON Schema (SHA-256) for a record of an AI-assisted change, an
  offline validator and `agent-tracer evidence validate|schema|digest`. a743b42, 9488500; PR #34, merged
  2026-12-20. See [docs/evidence-pack.md](docs/evidence-pack.md).
- **Session overview**: one-line summaries of recent runs (`GET /api/overview`). 5d42ab5; PR #30, merged 2026-12-13.
- **Labels** on sessions, model/tool calls and events. d06c518; PR #29, merged 2026-12-13.
- **OTLP/JSON export** of a session as GenAI spans, optionally sent to an OTLP endpoint. 153dbca; PR #28,
  merged 2026-12-13.
- **Trace MCP server**: read-only MCP access so coding agents can query their own traces. ee03cad; PR #27,
  merged 2026-12-13.
- **Token and cost totals** per model and per tool. 658ca6e; PR #26, merged 2026-12-13.
- **Secret redaction** of trace payloads before they are stored. d2207a2; PR #25, merged 2026-12-13.
- **SDK auto-instrumentation** for the OpenAI and Anthropic Python SDKs. 89a4bdc; PR #24, merged 2026-12-13.
- **OpenInference import** of spans and token counts from OTLP. 0662cdc, 2b1d606; PR #23, merged 2026-12-13.
- **Coding-agent log import**: Claude Code and Codex CLI session logs become traces. a68c2cb, ca9aec5;
  PR #22, merged 2026-12-13.
- **One-command install**: `pyproject.toml`, `agent-tracer open|serve`, the built UI bundled in the
  wheel. 70b015e; PR #21, merged 2026-12-13.
- **CI**: lint, pytest and the frontend build on every pull request (1f38d6d; PR #20, merged 2026-12-13),
  and an advisory PR Agent review (4e6dc5e, 45ad977; PR #19, merged 2026-12-11).
- **OTLP GenAI import** as metadata-only inspection sessions. e5b8f14; PR #15, merged 2026-12-11.

### Changed
- README section headings name features instead of versions; the versions moved here.
- Terminal sessions expire, and CI fixture exports are limited to boolean contracts. bcfbcd9; PR #16,
  merged 2026-12-06.

### Fixed
- Python 3.10 WebSocket idle handling and the preflight import. 73164e9; PR #16, merged 2026-12-06.

## [1.6] - 2026-11-27

README label only (the code still said 1.1.0).

### Added
- **HIL impact suggestions**: ranked remedies, targeting and verified LLM patches. cf6daaa; PR #14.

## [1.5] - 2026-11-27

README label only (the code still said 1.1.0).

### Added
- **Running HIL from the agent loop**: `hil` CLI, hooks, MCP server and skill. 0655741; PR #13.

## [1.4] - 2026-11-27

README label only (the code still said 1.1.0).

### Added
- **HIL performance gates**: impact prediction, scoped HIL plans and the PERF rule pack. 95b4b1e,
  bff8c4b; PR #12.

## [1.3] - 2026-11-27

README label only (the code still said 1.1.0).

### Added
- **Requirement cross-checks and a pre-edit gate** for the ISO 26262 rule pack. 5247683; PR #11.

## [1.2] - 2026-11-27

README label only (the code still said 1.1.0).

### Added
- **ISO 26262 rule pack**: evidence checks for agent-written code. 66143f9; PR #10.

## [1.1.0] - 2026-11-15

Last version set in code before 2.0 (`backend/main.py` and `frontend/package.json`).

### Added
- **Harness Advisor**: LLM judge, dashboard panel, verification plans and a savings ledger. 68d03bc; PR #9.

## [1.0.0] - 2026-11-15

Set in `backend/main.py` only; `frontend/package.json` still said 0.9.0.

### Added
- **Harness Advisor**: cross-session decomposition, detectors and recommendations. cc438e4; PR #8.
- Landed after 0.9.0 without their own version (merged 2026-11-01):
  **execution flame chart** in the debugger and sidecar (e03867b, b7601c7; PRs #4, #5),
  **live and recorded operation insights** drawer (172678a; PR #6) with a standalone sample (84531ff),
  and **goal alignment and source provenance** indicators (10d2f27; PR #7).

## [0.9.0] - 2026-10-31

Covers the README's v0.7, v0.8 and v0.9 milestones, which landed in one commit
([docs/INVESTIGATION.md](docs/INVESTIGATION.md)).

### Added
- **Investigation workspace**: durable traces and run comparison (v0.7), recorded replay and regression
  fixtures (v0.8), infrastructure correlation and controlled trials (v0.9). 626bcaa; PR #3.

## [0.6.0] - 2026-10-31

### Added
- **Potential root-cause diagnosis** for current runs, with evidence. f508959; PR #2.

## [0.5.0] - 2026-10-31

First commit after the initial one. Also holds the features the README labelled v0.3 and v0.4, which have
no earlier history in this repository.

### Added
- **Live debugger**: pause, step, resume, breakpoints over FastAPI, WebSocket and React; SQLite traces.
- **Live sidecar and external telemetry**, with the instrumentation client for your own harness.
- **Context Evolution Explorer**, **Context Efficiency Analyzer** (README: v0.3) and **Context Influence
  Lab** (README: v0.4).
- 4ec06ce; PR #1.

[Unreleased]: https://github.com/hardikashah-eng/agent-tracer/compare/c8f0d82f4e6fd0fc71f0748237357737b0d96aec...main
[1.6]: https://github.com/hardikashah-eng/agent-tracer/commit/c8f0d82f4e6fd0fc71f0748237357737b0d96aec
[1.5]: https://github.com/hardikashah-eng/agent-tracer/commit/61329cf04114ad65bd7b6207a08d6947f1ce9df6
[1.4]: https://github.com/hardikashah-eng/agent-tracer/commit/524f968289755a2fd8b5e00a6b7e528e37587830
[1.3]: https://github.com/hardikashah-eng/agent-tracer/commit/d6b0356c3ec041e833419b8d27c845dad141a45c
[1.2]: https://github.com/hardikashah-eng/agent-tracer/commit/f3002d002bb01f1ae829713e10aed51abc7db0c7
[1.1.0]: https://github.com/hardikashah-eng/agent-tracer/commit/f097afa981c380545afa19d29f701cf8d155e5b3
[1.0.0]: https://github.com/hardikashah-eng/agent-tracer/commit/c13fb2560b7cd8290ce06d4dae416eb49bd2d381
[0.9.0]: https://github.com/hardikashah-eng/agent-tracer/commit/825ab16208f49aebb96e25e7e21854cb4f0e61a1
[0.6.0]: https://github.com/hardikashah-eng/agent-tracer/commit/3827b455df5c6a857b55e164107439991910eb41
[0.5.0]: https://github.com/hardikashah-eng/agent-tracer/commit/63e9743389efb892023cc6947831e8a61ad8d348
