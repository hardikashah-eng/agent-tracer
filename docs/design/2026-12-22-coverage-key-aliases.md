# Coverage key aliases in the safety gate

Date: 2026-12-22 · Status: proposed · Scope: `backend/safety/extract.py` (`_coverage`)

## Problem

VERIF-002 compares the manifest's coverage targets (`statement`, `branch`, `mcdc`) with the
`coverage` dict on `verification.result` events. `_coverage` only renamed `line`, `decision`,
`mc_dc` and `mc/dc`. Coverage tools name these metrics differently:

| Tool | Keys | Before |
|---|---|---|
| lcov / genhtml | `lines`, `branches` | kept as `lines`/`branches`; blocker "statement coverage not reported" |
| istanbul / nyc json-summary | `statements`, `branches`, `lines: {"pct": 87.5}` | flat: unmatched; nested: dropped |
| gcovr `--json-summary` | `line_percent`, `branch_percent` | unmatched |
| Cobertura XML | `line-rate`, `branch-rate` (0–1) | unmatched |

So a session with full coverage failed the gate with a false blocker, and the remediation text
told the user to rename keys by hand.

## Change

- Strip a metric suffix (`percent`, `pct`, `rate`, `coverage`, separated by `_`, `-` or space).
- Map plural and variant names to the canonical metric (`lines`/`statements` → `statement`,
  `branches`/`decisions` → `branch`, `mc-dc` → `mcdc`, `functions` → `function`).
- Read istanbul's nested `{"pct": ...}` (or `percent`) objects.
- Scale by the suffix when it says the unit: `*_percent`/`*_pct` always divide by 100,
  `*_rate` is already a fraction. Bare names keep the old heuristic (`> 1` means percent).

## Trade-offs and assumptions

- `lines` maps to `statement`, matching the existing `line` → `statement` rule. Line and
  statement coverage are not identical in every language; the gate already treated them as one.
- If a payload carries two keys that map to the same metric, the later key wins (dict order).
- Count keys such as gcovr's `line_covered`/`line_total` are not coverage ratios; they stay under
  their own names, as before, and no manifest threshold reads them.
- Bare numbers keep the ambiguous `> 1` heuristic, so a bare `1` still reads as 100%.
- String values like `"87.5%"` are still ignored.

## Tests

`tests/test_safety_coverage_keys.py` (no FastAPI import) runs `check_session` end to end for each
tool's key names and unit-tests the alias and scaling rules.
