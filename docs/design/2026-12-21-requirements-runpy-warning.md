# Run `python -m backend.safety.requirements` without a runpy warning

Date: 2026-12-21. Status: implemented. Follow-up from PR #48 (safety and HIL walkthrough).

## Problem

The documented Jira conversion command printed this on every run:

```
<frozen runpy>:130: RuntimeWarning: 'backend.safety.requirements' found in sys.modules after
import of package 'backend.safety', but prior to execution of 'backend.safety.requirements';
this may result in unpredictable behaviour
```

`python -m a.b.c` imports package `a.b` first, then runs `c` as `__main__`. `backend/safety/__init__.py`
imported `.requirements` (and so did `report.py` and `preflight.py`), so the module was already loaded
when runpy came to run it. The code then existed twice, as `backend.safety.requirements` and as
`__main__`, each with its own `Baseline` class. The conversion was correct, but the warning is noise
in CI logs and in the walkthrough, and it makes a safety tool look unreliable to the engineer reading it.

## Goal

The command runs clean, every existing import path keeps working, and a test stops the pattern coming back
in any `backend` package.

## Goals and non-goals

- Goal: no warning, even under `-W error::RuntimeWarning`.
- Goal: `from backend.safety import Baseline, from_jira, load_baseline` and
  `from backend.safety.requirements import Baseline, main, ...` keep working and return the same objects.
- Goal: the CLI's name, arguments and output stay the same.
- Non-goal: changing how baselines are parsed or checked.
- Non-goal: a combined `python -m backend.safety <subcommand>` CLI.

## Design

- Move the library code (`DEFAULT_APPROVED`, `Baseline`, `load_baseline`, `from_jira`) unchanged into a
  new `backend/safety/baseline.py`.
- Keep `backend/safety/requirements.py` as the command line only. It re-exports the baseline names so
  old imports still work.
- Point `__init__.py`, `report.py`, `preflight.py` and `hook.py` at `.baseline`. Nothing in the package
  now imports `.requirements`, so runpy finds it unloaded.

## Alternatives considered

- **Lazy package `__init__` (PEP 562 `__getattr__`).** Defers all imports, but `backend.safety.extract`
  and `backend.safety.preflight` are both submodules and functions of the same name. Once a submodule is
  loaded, the import system binds the package attribute to the module, so `from backend.safety import
  preflight` could return the module instead of the function, depending on import order. Too fragile.
- **Silence the warning** with `warnings.filterwarnings` or `PYTHONWARNINGS`. Hides the double-module
  problem rather than removing it.
- **Move the CLI to `backend/safety/__main__.py` as a subcommand.** Changes a documented command and the
  gate CLI's argument parsing. A bigger change for the same result.

## Testing

`tests/test_runpy_entrypoints.py`:

- Scans `backend/` for modules (other than `__main__.py`) with an `if __name__ == '__main__':` guard and,
  in a fresh interpreter, checks that importing the parent package does not load them. Covers
  `safety.requirements`, `safety.hook`, `hil.hook`, `hil.mcp_server`, `perf.plan` and the top-level CLIs.
  A guard test makes sure the scan is not empty.
- Runs `python -W error::RuntimeWarning -m backend.safety.requirements` on a small Jira export and checks
  the baseline written.
- Checks the old and new import paths return the same objects.

Before the fix, three of these fail. Also checked by hand: `python -m examples.safety_demo` and the
`python -m backend.safety` gate give byte-identical output before and after.

## Risks

- Code that patched `backend.safety.requirements.Baseline` (for example `unittest.mock.patch`) would no
  longer affect `report.py`, which now looks names up in `baseline`. Nothing in the repo does this.
- The runnable-module test starts one interpreter per module, about 2 s in total.

## Trade-offs and assumptions

- One more module in the package, in exchange for a clean split: library code in `baseline.py`, command
  line in `requirements.py`.
- Assumes no external code relies on `backend.safety.requirements` being loaded as a side effect of
  `import backend.safety`. It is still importable directly.
- The scan skips a package whose import needs a missing optional dependency, rather than failing.

## Follow-ups

- PR #48's design notes list this warning as open; drop that line once both land.
- Consider one `python -m backend.safety requirements ...` entry point if the safety CLIs grow.
