# Pair end events that carry no call_id with the call they finish

## Problem

`Tracer.emit` stamps a `call_id` on every `tool.before` / `llm.before`. For an end event that
arrives without one, it fills in the id only when exactly one same-name call is pending. Two gaps
followed from that:

1. **Usage report.** `backend/usage.py` `_pair_calls` let an id-less end take only an open call
   whose start had no id either. Starts recorded by the tracer always have an id, so an id-less
   end (two same-name calls running at once, or an importer that drops ids on ends) became an
   orphan, and its start stayed open. Example, recorded through `Tracer.emit`:

   | seq | event | call_id |
   |-----|-------|---------|
   | 1 | `llm.before chat` (model gpt-x) | `a` (stamped) |
   | 2 | `llm.before chat` (model gpt-x) | `b` (stamped) |
   | 3 | `llm.after chat` | none |
   | 4 | `llm.after chat` | none |

   On main the report showed 4 calls, 2 of them never finished, no durations and $0 inferred
   cost, because the model sits on the start and the orphan ends had none. The advisor's
   `build_trace` read the same events as 2 finished calls.

2. **`.failed` ends in the tracer.** `emit` cleared the pending list only for `.after` and
   `.error`. A `tool.failed` / `llm.failed` end (a kind the usage report, overview, OTLP export and
   advisor all treat as a failed end) got no id and left its call pending. The next serial call of
   the same name then had two pending ids, so its end got none too. That broke the documented
   promise that serial before/after calls pair automatically.

## Change

- `_pair_calls`: an end without a `call_id` takes the oldest open call of its name, preferring one
  whose start also had no id. If that call had an id, it is dropped from the id index, so a later
  end with that id is an orphan instead of overwriting the pairing. An end that carries an unknown
  id still never takes another call (unchanged).
- `Tracer.emit`: `tool.failed` and `llm.failed` are end kinds, like `.after` and `.error`.

## Trade-offs and assumptions

- FIFO is a guess when same-name calls really overlap. It matches what the advisor already does
  and keeps call counts, durations and costs right in total; per-call attribution can still be
  swapped. `docs/INVESTIGATION.md` already says concurrent same-name calls must pass explicit ids.
- The tracer still does not stamp a guessed id on an ambiguous end, so stored events are not
  rewritten with a possibly wrong id. Consumers that pair by `call_id` alone (overview open-call
  count, labels, OTLP export) still treat such ends as unmatched; left as follow-ups.
- `.incomplete` ends stay importer-only and are not added to the tracer's end kinds.
