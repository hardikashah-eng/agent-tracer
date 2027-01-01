# `evidence digest -o` reports an unwritable output path as exit 2

Date: 2026-12-24 · Status: proposed

## Problem

`agent-tracer evidence digest pack.json -o sealed.json` writes the sealed pack with
`Path(args.output).write_text(...)` and nothing catches a failure. When the folder in `-o`
does not exist, or `-o` names a directory, the command dies with a Python traceback and
exit code 1.

`docs/evidence-pack.md` gives the exit codes as `0` valid, `1` at least one pack is invalid,
`2` a file could not be read. A CI step that seals packs and branches on the exit code reads
the traceback's 1 as "the pack is invalid", which is wrong: the pack is fine, the output path
is not. The reading side of the same command (`load_pack`) already turns `OSError` into a
one-line `error: ...` and exit 2.

## Change

`_digest` in `backend/evidence/__main__.py` catches `OSError` from the write, prints
`error: cannot write <path>: <reason>` on stderr and returns 2. The digest is not printed on
stdout in that case, so a script never pairs a digest with a sealed file that does not exist.
The success path is unchanged.

## Trade-offs and assumptions

- An unwritable output is grouped with unreadable input under exit 2 ("a file could not be
  read or written") rather than getting a new code; adding a code would change the documented
  contract for every caller.
- The folder is not created: a typo in `-o` should fail loudly, not leave a pack somewhere
  unexpected. This matches how the other CLIs here treat output paths.
- The digest is withheld on failure even though it was computed; callers that only want the
  digest can run without `-o`.

## Tests

`tests/test_evidence_digest_output_errors.py`: missing folder and directory targets exit 2
with one stderr line and no stdout, through both `python -m backend.evidence` and
`agent-tracer evidence`; a writable target still seals. The first three fail on main.
