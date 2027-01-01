# Advisor OTLP import: null and malformed integer fields

Date: 2026-12-23
Status: implemented

## Problem

`backend/advisor/otel.py` (the converter behind `python -m backend.advisor --otel`) called
`int(...)` directly on `startTimeUnixNano`, `endTimeUnixNano` and every `intValue` attribute.
The protobuf JSON mapping lets an exporter write `null` for an unset field, and some do. One
such span raised `TypeError` and aborted the whole import. A malformed value (`"soon"`) raised
`ValueError` the same way. A span with no start but a valid end got a start of 0, so its
duration was measured from the Unix epoch (about 1.7e12 ms).

## Change

- One helper, `_int`, reads OTLP/JSON 64-bit integers: a JSON number or a decimal string.
  `null`, booleans and other text count as missing. It is used for both timestamps and
  `intValue` attributes, so they are handled the same way.
- A missing start falls back to the end, and a missing end falls back to the start, so a
  span with one usable timestamp gets zero duration. With neither, both are 0, as before.
- A missing `intValue` becomes `None`, which the converter already treats as an absent attribute.

## Trade-offs

- Falling back instead of rejecting: the server-side importer (`backend/otlp.py`) rejects a
  GenAI span without a valid start. The advisor is an offline, best-effort report over whole
  exports, so dropping one span's timing is better than losing the run. The span still counts
  as a call, with zero duration.
- Negative decimal strings are accepted for `intValue` (signed in OTLP). Timestamps are not
  range-checked further; a negative timestamp is left as given.
