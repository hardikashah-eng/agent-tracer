# Compare: one extra repeated call no longer shifts every later call

Date: 2026-12-24
Status: proposed
Code: `backend/comparison.py` (`_align`, `_signature`), `tests/test_comparison_repeated_calls.py`

## Problem

`compare()` keys each step by `(kind, step_id or name, occurrence)` and runs `difflib.SequenceMatcher`
over those keys. When the candidate run makes one extra call of a tool early on (a retry, an extra
`fetch`), every later call of that tool gets an occurrence number one higher than its baseline twin.
The keys still line up one-for-one, so `fetch #2` (the retry) is compared with the baseline's
`fetch #2`, the candidate's `fetch #3` with the baseline's `fetch #3`, and so on:

| Baseline | Candidate | Reported on main |
|---|---|---|
| fetch u1 | fetch u1 | — |
| fetch u2 | fetch retry | changed |
| fetch u3 | fetch u2 | changed |
| — | fetch u3 | added |

A reader expects one `added` step (the retry). The dashboard compare view and the `compare_sessions`
MCP tool show every later call as changed, and `first_divergence` points at the wrong pair.

## Change

Alignment is two-level:

1. Match identical steps first: `SequenceMatcher` over a signature of identity (kind, step_id/name,
   without the occurrence number) plus the normalized payload (as sorted JSON; `repr` if the payload
   cannot be serialised). Equal blocks are left out of the report.
2. Inside each block between those anchors, `SequenceMatcher` over identity alone pairs same-tool steps
   as `changed`; what is left is `added`, `missing`, or paired in order as before.

The `indexed()` keys, the `differences` entry shape and the `step` field are unchanged, so the API,
the MCP tool and the UI read the same fields.

## Trade-offs and assumptions

- Payload equality is now part of alignment. Two identical calls are treated as the same step even
  if their occurrence numbers differ; that is the point, but it means a reordered identical call is
  not reported as moved.
- When a changed step sits between anchors, it pairs with the nearest same-identity step in order.
  With several changed calls of one tool in a block, the pairing is in order, not by similarity.
- Cost stays O(n²) worst case in `SequenceMatcher`, plus one JSON dump per step.
- `step` still names the baseline's occurrence number (`key_a or key_b`). After an insertion the
  candidate's number can differ; `candidate_seq` gives the candidate position.

## Interaction with open PRs

- #76 (`step_key` for unhashable step ids) edits `indexed()` and the imports; this change does not
  touch those lines and uses `from json import dumps as _json_dumps` to avoid a duplicate `json` binding.
- #177 (`replaced` type) edits the `differences.append` block. Once both merge, a same-tool pair whose
  occurrence numbers differ (because of an earlier insertion) and whose payload differs is labelled
  `replaced` there, since #177 compares full keys. Comparing `key_a[:-1] != key_b[:-1]` in #177 would
  keep it `changed`; left as a follow-up for whichever merges second.
