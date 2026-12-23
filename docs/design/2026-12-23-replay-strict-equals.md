# Replay contracts: JSON equality, so `true` is not `1`

Date: 2026-12-23 · Status: implemented · Scope: `backend/replay.py` (`evaluate`, `RecordedTools.call`)

## Problem
Recorded-replay contracts are documented as exact equality checks (docs/INVESTIGATION.md),
and the SDK is documented to verify exact requests. Both used Python `==`, where `bool` is a
subclass of `int`: `True == 1`, `False == 0`, `1.0 == True`, and the same inside lists and
objects. So:

- `{"path": ["success"], "equals": true}` (the UI's default contract) passed when the tool
  returned `"success": 1`; `equals: false` passed on `0`; `equals: 1` passed on `true`.
- `python -m backend.replay fixture.json` exited 0 for those, so a CI regression gate passed.
- An intervention that replaced `"success": true` with `"success": 1` reported
  `outcome_changed: false`.
- `replay_workflow` accepted a request with `{"dry_run": 1}` as the recorded `{"dry_run": true}`.

## Change
Add `json_equal(a, b)`: booleans equal only booleans; objects and arrays compare recursively
with the same rule; everything else uses `==`. Use it for assertion results and for
recorded-request matching.

## Trade-offs and assumptions
- Numbers still compare by value (`1 == 1.0`) because JSON has one number type and a
  fixture written by another tool may print `1.0`. Making ints and floats distinct would
  break such fixtures for no safety gain.
- Lists and tuples compare as arrays. A `replay_workflow` caller passing a tuple where the
  recording (JSON) has a list now matches instead of failing; that is the JSON reading.
- Fixtures that passed only because of `true == 1` now fail. That is the intended fix, but it
  can turn a green CI fixture red; the report shows `actual` next to the assertion.

## Not changed / follow-ups
- Assertion paths still cannot index into arrays (`["result", 0]` gives `missing_path`), and
  the HTTP model types `path` as `list[str]`; supporting indices is a feature change touching
  `backend/main.py`, which many open PRs edit.
- A missing path is reported as `{"missing_path": [...]}`; an assertion whose `equals` is that
  exact object would pass. Unlikely in practice; a separate flag would close it.
