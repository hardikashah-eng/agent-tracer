# API-only builds leave the UI out

Date: 2026-12-24 · Scope: `setup.py`, `tools/bundle_ui.py`, `tests/test_api_only_build.py`

## Problem

`setup.py` promises that `AGENT_TRACER_SKIP_UI_BUILD=1` builds an API-only wheel, and the
2026-12-12 one-command-open design says the same. On main it only skips the call to
`bundle_ui()`. Three things go wrong:

1. **A UI left on disk ships anyway.** After `python tools/bundle_ui.py` (the README's way to
   serve the UI) or any earlier full build, `backend/ui/` stays in the checkout, and
   `package-data` (`ui/*`, `ui/**/*`) puts it into `build/lib`, the wheel and the sdist even with
   `AGENT_TRACER_SKIP_UI_BUILD=1`. `agent-tracer open` then serves an old UI against a newer API.
2. **A UI left in `build/lib` ships anyway.** setuptools never clears `build/lib`. Once a build
   copied `backend/ui` there, every later wheel built in that checkout contains it, even after
   `backend/ui` is deleted, with the skip flag, or when the hook says "building API-only package".
3. **The note is never shown.** The hook calls `self.announce(message, level=2)`. setuptools 68+
   (the minimum in `pyproject.toml`) logs through `logging`, where 2 is below DEBUG, so "npm not
   found; building API-only package (install Node 20+ for the UI)" is dropped even with `-v`.

Reproduced on main with `python3 setup.py build_py` / `sdist` on a copy of the tree.

## Change

- `BuildPyWithUI.run()` removes `build/lib/backend/ui` before building, so the build holds what
  `backend/ui` holds now, or no UI.
- With the skip flag, `BuildPyWithUI.find_data_files()` drops every file inside `backend/ui`.
  It filters by directory for every package, because setuptools also finds `backend/ui` and
  `backend/ui/assets` as namespace packages (`backend.ui`, `backend.ui.assets`) and lists the
  UI files under them once an egg-info manifest exists. The same list feeds the sdist.
- The note is announced at `logging.WARNING`, so it shows at default verbosity and with `-q`.
- `tools/bundle_ui.py` gains `skip_requested(env)` and `without_ui(files, ui_dir)`, small pure
  helpers that setup.py imports (it already imports `bundle_ui` from there).

## Trade-offs and assumptions

- The skip flag now means API-only even when a UI was staged by hand. Anyone who used it to mean
  "don't run npm, ship what's in `backend/ui`" should instead leave it unset: `bundle_ui()`
  already copies a fresh `frontend/dist` without npm, and keeps `backend/ui` when there are no
  frontend sources (the sdist case).
- Clearing `build/lib/backend/ui` costs one re-copy of the UI per build (a few hundred KB).
- `pip install -e .` in the default (lenient) editable mode still sees `backend/ui` through the
  source tree; the flag is about built packages.

## Tests

`tests/test_api_only_build.py`: pure tests for the two helpers, and subprocess tests that run the
real `setup.py build_py` / `sdist` on a small copy of the packaging files in `tmp_path` with an
empty `PATH` (no npm, no network). The subprocess tests skip when setuptools is not installed.
Six of seven fail on main; the seventh pins that a normal build still ships the UI on disk.
