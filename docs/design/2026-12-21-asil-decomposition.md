# Accept ASIL decomposition labels in the requirements baseline and manifest

Date: 2026-12-21. Status: proposed.

## Problem

ISO 26262-9 clause 5 writes a decomposed safety requirement as its own ASIL
followed by the parent's ASIL in brackets: `ASIL B(D)`, `C(D)`, `A(B)`,
`QM(B)`. Requirements tools export these labels as they are. On main,
`requirements.Baseline` stripped the word "ASIL" and passed what was left
(`B(D)`) to `asil_rank`, which raised `Unknown ASIL 'B(D)'`. One decomposed
requirement in an export made the whole baseline fail to load, so the REQ
rules, preflight and the safety hook could not run against it. Manifest
components had the same limit: `"asil": "ASIL B(D)"` (or even `"ASIL B"`)
raised.

## Decision

- Add `manifest.parse_asil(label) -> (level, parent)`. It accepts `B`, `ASIL B`,
  `asil-b`, `QM`, and the decomposition forms `B(D)`, `ASIL B(D)`,
  `B (ASIL D)`, `QM(B)`, case-insensitively.
- The **development level** (the ASIL outside the brackets) is the ASIL the
  checker uses everywhere: `item['asil']`, component `asil`, escalation in
  `report._escalate`, `max_asil`, `requirements_for` and the REQ-003
  under-classification check. Verification, coverage and review depend on the
  level the element is developed to, which is the point of decomposition.
- The parent ASIL is kept as `asil_decomposed_from` on baseline items and
  manifest components, and in the report's requirement summary, so the
  evidence record still shows the trace to the parent. The raw label is kept as
  `asil_label` on baseline items.
- Labels are validated: the parent must be A to D and at least the development
  level (`D(B)` and `B(QM)` raise). A bare `"ASIL"` still reads as QM, as it
  did before.

## Trade-offs and assumptions

- Checking at the development level means a `B(D)` change gets ASIL B
  verification, not ASIL D. That is what ISO 26262-9 decomposition allows,
  but only if the decomposition itself is valid (sufficient independence of
  the decomposed elements, and integration and confirmation measures at the
  parent ASIL). The checker does not verify independence; that stays with the
  safety case.
- `default_asil`, `blocking_asil` and the `asil_requirements` keys stay strict
  (plain levels only): they describe policy, not elements, and a decomposition
  label there would be a mistake.
- Manifests that used `"ASIL B"` for a component used to fail and now load.

## Overlap

PR #49 moves the `Baseline` class from `requirements.py` to a new
`baseline.py`. This change edits two lines inside that class, so whichever PR
merges second needs the same two-line change applied in the other file
(replace the `upper().replace('ASIL', '')` normalisation with `parse_asil`).

## Follow-ups

- Optionally flag a decomposed requirement whose sibling elements share a
  component (an independence smell).
- Show the full label (`ASIL B(D)`) in the Markdown report.
