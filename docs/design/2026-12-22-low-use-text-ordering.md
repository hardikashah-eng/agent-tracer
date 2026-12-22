# large_low_use_result: date replayed assistant turns at their first sighting

## Problem

The Harness Advisor's `large_low_use_result` detector asks how much of a large tool result's
distinctive vocabulary reappears in assistant text written *after* the call. It built that list
from two sources: each model call's captured output at the call's seq, and every assistant
message inside every `context.snapshot` at that snapshot's seq.

A prompt snapshot replays the whole conversation. An assistant turn written before a tool call
therefore reappears in every snapshot taken after it, and was dated at those later seqs. Earlier
turns counted as evidence that a later result was used. When an earlier turn already discussed
the same records (a re-fetch, a second search over the same data), the later result looked well
used and the finding was hidden.

## Change

`detectors._assistant_text_by_seq(trace)` builds the list instead:

- every captured model output stays at its own call's seq (unchanged);
- a snapshot's assistant message whose text matches a captured output is dropped, since that
  output is already listed at the seq it was written;
- any other snapshot assistant message is listed once, at the earliest snapshot that holds it.

Text is matched on a key: stripped strings, or sorted-key JSON for structured outputs.

## Trade-offs and assumptions

- The earliest snapshot is an upper bound on when uncaptured text was written. If the first
  snapshot holding an uncaptured turn comes after the tool call, that turn still counts as later
  text, as before. Positional matching inside a snapshot (messages after the tool's own result)
  would be tighter, but snapshots carry no reliable link from a tool message to a tool call.
- A model output and its snapshot copy only match when the serialised text is identical. A dict
  output stored in a snapshot as unsorted JSON stays a separate entry, dated by first sighting.
- The detector can now report more findings on traces where earlier turns overlapped a later
  result. It can also report fewer: when the only "later" text for a call was a replayed earlier
  turn, there is now no later text and the call is skipped, as for any call with nothing after it.
  Such findings rested on text written before the call, so they were not evidence either way.
  The bundled demo (`examples/advisor_demo.py`) is unchanged: 60 findings before and after.

## Tests

`tests/test_advisor_low_use_ordering.py` (no FastAPI import): a replayed earlier turn with a
captured output, a replayed earlier turn known only from snapshots, and a guard that text
written after the call still counts as use.
