# Advisor demo: stable `ledger.json` across reruns

Date: 2026-12-24

## Problem

`python -m examples.advisor_demo` regenerates committed files under
`examples/advisor/` and `docs/samples/`. Everything it writes is synthetic and
seeded, except the one ledger entry: `backend.advisor.ledger.make_entry` stamps
`recorded_at` with `time.time()`. Each run therefore rewrote
`examples/advisor/ledger.json`, and the checkout showed a change after every demo
run, although the demo's docstring calls its data deterministic.

## Change

The demo sets the entry's `recorded_at` to its synthetic `applied_at`
(`BASE_TS + 6.5 h`), the moment the retry guard is applied on the demo timeline.
The committed `ledger.json` is regenerated once with that value. `make_entry` is
unchanged: real ledger entries still record wall-clock time.

## Why not elsewhere

- Making `make_entry` take a clock would touch the advisor package for a demo-only
  need; nothing in the advisor reads `recorded_at`, so the demo can pin it locally.
- Writing the demo's output to a temp directory would stop it refreshing the
  committed sample files, which the README and `docs/HARNESS_ADVISOR.md` tell
  readers to generate with this command.

## Tests

`tests/test_advisor_demo_determinism.py` runs the demo into temporary roots
(patching `ROOT` and `OUT`) and checks that two runs give byte-identical
`ledger.json` and that `recorded_at` equals the synthetic `applied_at`. Both fail
on main. No FastAPI needed.
