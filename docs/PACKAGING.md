# Packaging: the wheel, the sdist and the check

`pipx install agent-tracer` then `agent-tracer open` should show the UI with no Node and no
checkout. That only holds if the wheel carries the built React UI and every file it loads, and if
the sdist can build such a wheel on a machine without Node. This page says how both are built and
how CI checks them before anything is published.

## What ships where

| Archive | Carries | Does not carry |
| --- | --- | --- |
| wheel (`agent_tracer-<version>-py3-none-any.whl`) | `backend/` (every module and package data such as the evidence-pack schemas), the built UI in `backend/ui/`, the `agent-tracer` command | tests, tools, frontend sources, `node_modules`, bytecode, trace stores, `.env` |
| sdist (`agent_tracer-<version>.tar.gz`) | everything the wheel has, plus `setup.py`, `pyproject.toml`, `tools/bundle_ui.py` (imported by `setup.py`) and the tests | frontend sources: without `frontend/package.json`, `setup.py` keeps the prebuilt `backend/ui` and never runs npm |

`MANIFEST.in` adds `tools/bundle_ui.py` to the sdist and names the prebuilt `backend/ui`
explicitly (package data already brings it in with current setuptools). Before it, building a
wheel from the sdist failed with `ModuleNotFoundError: No module named 'bundle_ui'`, which is what
`pip install agent-tracer-<version>.tar.gz` does.

## Build both archives

From a checkout with Node 20+ and Python 3.10+:

```bash
npm ci --prefix frontend && npm run build --prefix frontend
python tools/bundle_ui.py --skip-build      # copy frontend/dist into backend/ui
python -m pip install build
python -m build --outdir dist .             # the sdist, then the wheel built from it
python tools/check_dist.py dist/*.whl dist/*.tar.gz --source .
```

Stage the UI before `python -m build`: the sdist takes `backend/ui` as it is on disk, and the
wheel is then built from the sdist, where there are no frontend sources to build from.

For an API-only build, set `AGENT_TRACER_SKIP_UI_BUILD=1` and pass `--no-ui` to the check.

## The check

`tools/check_dist.py` reads each archive without extracting it and fails, listing every problem,
when:

- a UI page is missing: `backend/ui/index.html`, and with `--source` one page for each
  `frontend/*.html` (today `index.html` and `sidecar.html`);
- a page loads a local file (a `src` or `href` such as `/assets/index-1a2b.js`) that is not in the
  archive, or loads no JavaScript at all;
- with `--source`, a file under the checkout's `backend/` is not packaged (a new module directory
  or a data file such as a schema that `package-data` does not match);
- the wheel's metadata name or version does not match its file name, the
  `agent-tracer = backend.cli:main` console script is missing, or anything other than `backend/`
  and the `.dist-info` sits at the top level;
- the sdist lacks `pyproject.toml`, `setup.py`, `PKG-INFO`, `README.md` or `tools/bundle_ui.py`,
  or carries `frontend/package.json`;
- either archive holds `node_modules`, Python bytecode, a SQLite trace store or a `.env` file.

```text
$ python tools/check_dist.py dist/*.whl dist/*.tar.gz --source .
ok   dist/agent_tracer-2.0.0.dev0-py3-none-any.whl (151 files, UI with 4 assets)
ok   dist/agent_tracer-2.0.0.dev0.tar.gz (187 files, prebuilt UI with 4 assets)
```

The counts above are illustrative; they change with the code.

## CI

`.github/workflows/package.yml` runs on every pull request into main and on pushes to main. It
builds the UI, builds the sdist and the wheel with `python -m build`, runs the check, then installs
the wheel into a fresh virtualenv outside the checkout and runs `agent-tracer serve`, fetching `/`
and the first `/assets/` script it loads. Nothing is published; publishing to PyPI is TRC-04.

`tests/test_check_dist.py` covers the check on small in-memory archives and, where setuptools is
installed, builds a real sdist from a copy of the checkout and runs `setup.py build_py` inside it
with no npm on `PATH`, the step that failed before `MANIFEST.in`.
