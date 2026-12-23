# duplicate_fetch: only claim identical results after comparing two

Date: 2026-12-22 · Status: implemented · Area: `backend/advisor/detectors.py`

## Problem
`duplicate_fetch` groups successful read calls by tool and arguments, then sets
`identical_results` from the number of distinct result hashes, counting only calls
whose result was captured. With no captured results the set is empty, `len(...) <= 1`
holds, and the finding says the calls "returned the same result" with
`identical_results: True`. With one captured result the same happens. Both claims rest on
no comparison at all. Traces that drop or redact tool results (privacy settings, OTLP
imports without result bodies) hit this every time.

## Decision
- `identical_results` is now three-valued: `True` when at least two captured results
  hash the same, `False` when at least two differ, `None` when fewer than two were captured.
- The detail sentence says "returned the same result" only when `identical_results is True`.
- New metric `results_compared` records how many captured results were compared.

## Unchanged
Whether the finding fires, its severity, savings estimate, evidence seqs and
recommendation text. A repeated identical read is still worth memoizing whether or not
its results were captured.

## Trade-offs
- `None` instead of `False` for "not enough data": honest, but a consumer that tested
  `identical_results == False` would now miss the unknown case. Nothing in the repo reads
  this field today.
- A tool that legitimately returns `null` is still treated as "no captured result",
  as before; the trace format does not tell those apart.
