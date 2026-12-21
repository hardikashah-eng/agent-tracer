# Check that the wheel and sdist carry the UI (TRC-03, CI part)

## Problem

agent-tracer's install story is `pipx install agent-tracer` then `agent-tracer open`. `setup.py`
already bundles the built React UI into `backend/ui` and `pyproject.toml` lists it as package data,
but nothing proves that a built wheel actually contains the UI and every file its pages load. A
renamed Vite output, a new page, a new data file or a new module directory can drop out of the
wheel silently, and the first person to notice is a user who sees "UI not bundled".

Building the sdist on main also shows a real bug: the sdist omits `tools/bundle_ui.py`, which
`setup.py` imports at the top, so building a wheel from the sdist (what
`pip install agent-tracer-<version>.tar.gz` and `python -m build` do) fails with
`ModuleNotFoundError: No module named 'bundle_ui'`.

## Backlog item and goal

- **TRC-03 (P0)**, "Jan: Adoptable 2.0 beta": *PyPI package with the built UI in the wheel.*
  Depends on TRC-01 (license, PR #32) and TRC-02 (version, PR #37).
  - Verification: *CI builds the wheel and checks the UI assets are inside.*
  - Validation: `pipx install agent-tracer` then `agent-tracer open` works on clean macOS, Linux
    and Windows.
- This change is the verification half, which needs neither dependency: it works on main today
  and stays correct when the license and version PRs merge. Publishing (TRC-04) and the three-OS
  timed install (TRC-06) build on it.
- Product goal: the best tracing and analysis tool for developers, on a laptop or in the cloud. A
  tool that does not install cleanly is not adopted, however good its traces are.

## Goals

- A checker that reads a wheel and an sdist and names every missing UI page, missing asset,
  unpackaged backend file, wrong metadata, missing entry point and file that must never ship.
- Fix the sdist so a wheel builds from it with no Node and no network, keeping the prebuilt UI.
- A CI job that builds the archives as a release would, runs the checker, installs the wheel in a
  clean virtualenv and fetches the UI page and its first script from `agent-tracer serve`.
- No new runtime dependency; the checker uses the standard library only.

## Non-goals

- Publishing to PyPI or TestPyPI (TRC-04), signing, SBOMs.
- macOS and Windows install runs and the 5-minute timing (TRC-06).
- The license file and the single version source (TRC-01, TRC-02).
- Changing how `setup.py` or `tools/bundle_ui.py` build the UI.

## Design

**`MANIFEST.in`** adds `tools/bundle_ui.py` to the sdist, names the prebuilt UI with
`graft backend/ui` (package data already brings it in; the line keeps it in if `package-data`
changes) and excludes bytecode and SQLite files. Frontend sources stay out on purpose: `bundle_ui` already returns early
when `frontend/package.json` is absent and keeps `backend/ui`, so a wheel built from the sdist
never runs npm. This is the path `bundle_ui` was written for ("no frontend sources").

**`tools/check_dist.py`** opens each archive read-only (`zipfile`, `tarfile`; nothing extracted)
and checks:

- UI: `backend/ui/<page>` for each page, where pages are `frontend/*.html` of the checkout when
  `--source` is given, otherwise `index.html`. Each page's `src`/`href` values are parsed with
  `html.parser`; external URLs, protocol-relative URLs, `data:` URIs and fragments are skipped,
  query strings and fragments stripped, and every remaining path must be in the archive under
  `backend/ui/`. A page set that loads no `.js` fails as an empty build.
- `--source`: every file under the checkout's `backend/` (except `__pycache__`, bytecode and
  `backend/ui`) must be in the archive. This catches a new package directory or a data file
  (`.json`, `.jsonl`) that `package-data` does not match.
- Wheel: exactly one `.dist-info`; METADATA name normalizes to `agent_tracer` and its version
  equals the file name's; `[console_scripts] agent-tracer = backend.cli:main` (read with
  `configparser`, so a match in another section does not count); top level is only `backend/` and
  the `.dist-info`; `backend/__init__.py` and `backend/cli.py` present.
- Sdist: one top directory; `pyproject.toml`, `setup.py`, `PKG-INFO`, `README.md`,
  `tools/bundle_ui.py`; no `frontend/package.json`.
- Both: no `node_modules`, bytecode, `*.sqlite3*`/`*.db` stores or `.env`.
- `--no-ui` accepts an API-only build. Output is one `ok` or `FAIL` line per file plus one line per
  problem; exit code 1 on any problem.

**`.github/workflows/package.yml`** (new file, so it does not touch `tests.yml`, which PR #39
edits): Node 22 builds the UI, `tools/bundle_ui.py --skip-build` stages it, `python -m build`
(pinned `build==1.2.2.post1`) makes the sdist and then the wheel *from the sdist*, the checker runs
with `--source .`, and a fresh virtualenv outside the checkout installs the wheel, asserts
`find_ui_dir({})` is the packaged UI, starts `agent-tracer serve --port 8765`, and fetches `/` and
the first `/assets/*.js` it loads. Actions are pinned by SHA like the existing workflow; the token
is read-only and no secrets are used.

## Alternatives considered

- **Add the steps to `tests.yml`.** One workflow is tidier, but PR #39 edits that file; a separate
  workflow avoids a conflict and keeps the slower Node+build job from holding up the Python tests.
  It can be folded in later.
- **Include frontend sources in the sdist** so a downstream packager can rebuild the UI. Then any
  install from the sdist on a machine with npm would run `npm ci`, which needs the network and can
  fail offline. Shipping the prebuilt UI is the behaviour `bundle_ui` already expects.
- **Make `setup.py` tolerate a missing `tools/` directory.** Hides the problem instead of shipping
  the file; the build would silently lose the bundler's messages.
- **`check-wheel-contents` or `twine check`.** Useful generic checks, but neither knows which UI
  assets a page loads or that `backend/` must be packaged whole, and both add dependencies.
  `twine check` belongs in the publish job (TRC-04).
- **Compare against `git ls-files`.** Exact, but needs git in the check; walking `backend/` in a
  clean CI checkout gives the same list.

## Testing

- `tests/test_check_dist.py`: 15 unit tests on in-memory wheels and sdists (good archives pass;
  each problem class is named exactly; asset parsing skips external URLs; CLI output and exit
  codes), plus one integration test that copies `pyproject.toml`, `setup.py`, `README.md`,
  `MANIFEST.in`, `tools/bundle_ui.py`, `backend/` and the two frontend pages into a temp dir with a
  stand-in UI, runs `setup.py sdist`, checks the sdist with `--source`, extracts it, and runs
  `setup.py build_py` with no npm on `PATH`. It is skipped where setuptools is not importable
  (Python 3.12+ virtualenvs), in which case the Package workflow covers it.
- Without `MANIFEST.in` the integration test fails with "missing tools/bundle_ui.py: setup.py
  cannot build a wheel without it", and building from main's sdist fails with the `bundle_ui`
  import error (both checked by hand).
- Not run here: `python -m build` and the wheel install (no network for build isolation, and the
  container's Debian setuptools cannot run `bdist_wheel` on Python 3.13). The Package workflow runs
  both.

## Risks

- The Package workflow is new and has not run yet; its first run on the PR is the real test of the
  `serve` smoke step (port 8765 free on the runner, `<div id="root">` in Vite's output).
- `--source` fails on any stray file under `backend/` in a dirty local checkout; CI checkouts are
  clean. Use the check without `--source` locally if needed.
- A future page that loads its script with a relative path other than `./assets/...` or an
  absolute `/...` path is resolved against the UI root, which matches Vite's default `base: '/'`.
  A non-default `base` would need the checker to learn it.
- `*.db` is treated as a trace store; a legitimate `.db` data file would need an exception.

## Trade-offs and assumptions

- The checker hard-codes the project name, the console script and the sdist's required files. That
  is deliberate: they are the contract `agent-tracer open` depends on, and a change to them should
  fail CI until the checker is updated with it.
- The CI install runs on Linux and Python 3.12 only; macOS and Windows are TRC-06.
- `build` is pinned to `1.2.2.post1` without a hash, like `ruff` in `tests.yml`.
- Port 8765 is assumed free on a fresh hosted runner.

## Follow-ups

- TRC-04: reuse the same build steps in a tag-triggered publish job with trusted publishing, and
  add `twine check`.
- TRC-06: run the install and `agent-tracer open --no-browser` smoke on macOS and Windows, timed.
- When TRC-01 lands, consider requiring `LICENSE` in both archives and the license in METADATA.
- When TRC-02 lands, compare the wheel version with the single version source.
