# HIL event log: survive a torn append

## Problem

The HIL loop appends every event (`hil.plan`, `build.completed`, `hil.result`, ...) to
`.hil/events.jsonl`, one JSON object per line. `recorder.py` promises that "a tracer outage never
breaks the loop: the local log still has every event", and the warning it prints on an outage
points the user to this file.

A crash, a kill or a full disk in the middle of an append can leave a last line with no
newline. On main that had two effects:

1. `State.events()` ran `json.loads` on every line with no guard, so one torn line made every
   later read raise `JSONDecodeError`.
2. The next `log_event` opened the file in append mode and wrote its line straight after the
   fragment. The new event was glued onto the fragment, so it was unreadable too, and the damage
   moved from the end of the file to the middle, where no tolerant reader could tell it apart
   from real corruption. Every event after a crash was at risk of being the one lost (often the
   `hil.result` the user needs).

How events are used today: the HIL code writes the log (through `Recorder.emit`) and nothing in
`backend/` calls `State.events()` yet (nor does any open PR). The log is read by people, `jq`,
the tests and future tooling. So the writer side (effect 2) is the part with real impact today;
the reader side (effect 1) matters as soon as anything calls `State.events()`.

## Change

- **Writer** (`State.log_event`): before appending, look at the last byte of the file. If it is
  not a newline, the previous append was cut off: end the fragment with a newline and write a
  marker event `{"kind": "hil.log.torn", "name": "events.jsonl", ...}` before the new event. The
  new event always lands on its own line. Nothing is deleted or rewritten.
- **Reader** (`State.events()`): an unparseable line is skipped, with a note in
  `State.warnings`, only when it is the last non-blank line (a crashed or in-flight append) or
  the next line is a `hil.log.torn` marker (a fragment the writer already closed off). Any other
  unreadable line, or a line that is not a JSON object, raises `HilError` (exit code 2) naming
  the file and line number: that is corruption, not a crashed append, and silently skipping it
  would hide lost results.

## Alternatives considered

- **Skip every bad line.** Simplest, but hides real corruption in the middle of the log.
- **Truncate the fragment before appending.** Keeps the file clean, but it destroys bytes and
  races with another process that is appending at the same moment (the CLI, the hook and the MCP
  server can each run HIL commands).
- **Only fix the reader.** Leaves effect 2: the first event after a crash is still lost, and the
  fragment ends up in the middle where a strict reader then fails again.

## Trade-offs and assumptions

- The marker is a visible event in the log. Readers that count kinds see one extra
  `hil.log.torn` per crash; that is deliberate, as an audit trail of a lost event.
- The check-then-append is not atomic across processes. Appends of one short line are a single
  `write` with `O_APPEND` on local file systems, so another writer's line is not visible half
  written; at worst two writers both add a marker after the same fragment, and the reader handles
  that.
- Events are written as ASCII (`json.dumps` escapes non-ASCII), so a torn line cannot split a
  UTF-8 sequence in a valid line; the reader still decodes with `errors='replace'` so a torn
  tail never raises a decode error.
- The writer now opens the file in binary mode and always writes `\n`, also on Windows, where
  text mode used to write `\r\n`. Readers use `splitlines()`, which accepts both.

## Limits and follow-ups

- `state.json` and the calibration ledger have their own crash-safety work in open PRs
  (#133 for the ledger); this change covers only the event log.
- Nothing surfaces `State.warnings` yet because nothing calls `State.events()`; the first
  caller should print them.
