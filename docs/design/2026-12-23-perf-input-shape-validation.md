# Perf inputs: validate shape at load time

Date: 2026-12-23

## Problem

`python -m backend.perf.plan` maps `OSError` and `ValueError` to exit 2 with an
`error:` line. The perf manifest, baseline profile and calibration ledger were
parsed with `json.loads` and used as-is, so valid JSON with the wrong shape
escaped as `AttributeError`, `TypeError` or `KeyError` from deep inside the
loaders or the scorer. Examples on main:

| Input | Result on main |
| --- | --- |
| manifest is a list | `AttributeError: 'list' object has no attribute 'items'`, exit 1 |
| `"tasks": {...}` instead of a list | `AttributeError: 'str' object has no attribute 'get'` |
| `"name": ["a"]` | `TypeError: unhashable type: 'list'` |
| `"tiers": {"medium": "x"}` | `TypeError: '<' not supported ...` |
| profile is a list, or `"tasks": []` | `AttributeError` |
| `"metrics": [..]` in a profile task | `AttributeError` once a task is hit |
| calibration ledger is a list, or `patterns` is a list | `AttributeError` once a pattern fires |

Some wrong shapes did not crash but were wrong silently: `"paths": "src/x"`
is iterated per character, and a lone `*` character matches every file.

The same loaders back `python -m backend.perf`, `hil` (`_inputs`) and the
`/api/hil/impact` endpoint, which all catch `ValueError` the same way.

## Change

- `backend/perf/manifest.py`: `_read` returns a label (the file path, or
  "perf manifest" / "baseline profile" for in-memory objects) and wraps JSON
  decode errors with the path. `_validate_manifest` and `_validate_profile`
  check the fields the scorer and checker index into and raise `ValueError`
  as `<file>: <field> must be <expected>`. Existing checks (name/paths
  required, duplicate names, tier order) keep their meaning and gain the label.
- `backend/perf/plan.py`: `_read_calibration` checks the ledger is an object,
  `patterns` is an object of objects, and `confirmed`/`flagged` are numbers.

No blanket `except Exception` was added: an unexpected error is still a
traceback, so programming bugs are not relabelled as input errors.

## Trade-offs

- Stricter: a manifest whose `paths`, `scenarios` or list fields are a bare
  string, or whose `hot_share` is 0, now fails to load. Those configs either
  matched the wrong files or divided by zero, so failing is the safer default.
- Budget and metric *values* are not checked; `headroom` and the checker
  already skip non-numeric ones.
- `repetitions` values are only type-checked (numbers), not range-checked.
- The calibration check lives in `plan.py`; `python -m backend.perf` and
  `hil` read the ledger themselves (an open PR covers `hil`).
