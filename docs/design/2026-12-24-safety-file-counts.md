# Safety report: count files as files, not edits

## Problem

Three places in the ISO 26262 evidence check say "file(s)" but count edit events:

- TAMPER-001 (`backend/safety/rules.py`): "the agent edited N test file(s) and M source file(s)".
- REQ-003 (`backend/safety/rules.py`): "N edited file(s) are mapped to a lower ASIL".
- The session summary in the Markdown report (`backend/safety/report.py`): "Edits: N (M test files)".

An agent that edits one test file three times after a failing run produced "edited 3 test file(s)". A reviewer
signing off a safety case reads that as three tests changed, and may widen the review or ask which other two
tests moved. The counts only feed text: severities depend on whether the lists are empty and on ASIL, not on
the numbers, so the verdict was right and only the wording was wrong.

## Change

- Where the text says files, count distinct `path` values (`len({e.path for e in ...})`).
- Where the text says edits ("Edits: N", REQ-001 "cited by N edit(s)", untraced and scope rules), keep the
  event count.
- The summary line now reads `Edits: N to F file(s) (T test file(s))`, so both numbers are visible.
- `docs/samples/iso26262-report.md` regenerated with `python -m examples.safety_demo`; only the summary line
  changed and report digests are unchanged, because the summary line is not part of the digested JSON.

## Not changed

- `evidence_seqs` still lists every edit event, and finding `paths` still lists one entry per edit (so the
  Files column can repeat a path). Deduplicating `paths` changes the JSON report shape and the report digest,
  so it is left as a follow-up.
- Severity logic is unchanged.
