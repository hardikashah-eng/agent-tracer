# labels / otlp_export: `-o` into a missing directory, and `-o` write errors

## Problem

`python -m backend.labels export ... -o datasets/v1/labels.jsonl` and
`python -m backend.otlp_export --all -o traces/run.json` wrote with a bare
`Path(args.output).write_text(...)`. When the parent directory did not exist (a
fresh CI workspace), or the path was a directory or not writable, the `OSError`
escaped as a traceback and the process exited 1. For `otlp_export --endpoint ... -o
...`, that looked the same as a failed POST, which also exits 1.

## Change

- Both CLIs write `-o` through a small `_write_output()` helper: it creates missing
  parent directories (`mkdir(parents=True, exist_ok=True)`, as `SQLiteStore`,
  `SQLiteLabels` and open PRs #130/#131 for the perf and safety gates do) and turns
  any remaining `OSError` into one line on stderr:
  `error: cannot write labels|OTLP/JSON to <path>: ...`.
- A write error exits 2, the code #130/#131 use for a report that could not be
  written, and the "Wrote ..." line is not printed.

## Trade-offs

- Creating directories is a small side effect; it matches the rest of the repo and
  what users expect from `-o`.
- Exit 2 overlaps argparse usage errors. It keeps 1 meaning "the export to
  `--endpoint` failed" in `otlp_export`, which is the more useful split for CI.
- With `--endpoint` and `-o` together, the POST still happens first; if the POST
  succeeds and the file write fails, the run exits 2 after reporting both.
- The helper is duplicated in the two modules rather than shared, so this change
  doesn't touch a common module that other open PRs edit.

## Follow-ups

`usage.py`, `advisor/__main__.py`, `safety/requirements.py` and
`evidence/__main__.py` have the same bare `write_text` on `-o`; each is touched by
other open PRs, so they are left for separate changes.
