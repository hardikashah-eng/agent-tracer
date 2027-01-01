# Perf gate: `-o` into a missing directory, and report write errors

## Problem

`python -m backend.perf ... -o reports/perf.md` ran the whole gate, then called
`Path(args.output).write_text(...)`. When `reports/` did not exist (a fresh CI
workspace), or the path was a directory or not writable, the `OSError` escaped
as a traceback. Python then exits 1, which is the gate's own "gate failed"
code, so a passing gate looked like a failed one and the verdict was never
printed. `--update-calibration` ran after the report write, so the measured
outcomes were lost too; a ledger path in a missing directory crashed the same way.

## Change

- Writes go through `_write()`: it creates missing parent directories
  (`mkdir(parents=True, exist_ok=True)`, as `storage.py`, `labels.py` and the
  advisor ledger already do) and turns any remaining `OSError` into
  `error: cannot write <what> to <path>: ...` on stderr.
- When the report can't be written, stderr also gets `verdict <v> (report not
  written)`, and the exit code is 2 for a passing gate; a failing gate still exits 1.
- The calibration ledger is still updated after a report write error, and its
  own write error is reported the same way.

## Trade-offs

- Creating directories is a small side effect; it matches the rest of the repo
  and what CI users expect from `-o`.
- Exit code precedence: gate failure (1) wins over a write error (2), so CI
  that keys on 1 keeps meaning "gate failed".
- Other CLIs (`safety`, `advisor`, `usage`, `labels`, `otlp_export`,
  `safety.requirements`) have the same `write_text` pattern; they are left for
  follow-ups to keep this change small.
