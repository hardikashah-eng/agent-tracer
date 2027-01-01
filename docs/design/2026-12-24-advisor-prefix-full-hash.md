# Harness Advisor: hash the whole system prompt for cache-prefix stability

## Problem

`backend/advisor/decompose.py` builds a per-turn `prefix_hash` from the
snapshot's `tool_definitions_hash` and one identity per system/developer
message. When a message had no `content_hash`, that identity was
`str(content)[:200]`: the first 200 characters of the prompt.

- A system prompt that changes only after character 200 (a timestamp, a date or
  a dynamic tool list appended at the end, the most common way to break a
  provider prompt cache) gave the same `prefix_hash` on every turn. With a low
  cache-read ratio, `cache_prefix_unstable` saw zero prefix changes and raised
  no finding at all.
- `prefix_hash` carried 200 characters of raw prompt text into the JSON report.

`snapshot_context()` always sets `content_hash`, so it was not affected.
Snapshots written by other producers (`examples/advisor_demo.py`, harnesses
posting `context.snapshot` through `/api/external/sessions/{sid}/events`) carry
no `content_hash` and were.

## Change

A helper `_content_hash(m)` returns `content_hash` when present and otherwise the
SHA-256 of the whole content, serialised the way `snapshot_context()` does
(string as is, anything else as `json.dumps(..., ensure_ascii=False,
default=str)`). The two paths therefore agree on the same text, so a session
that mixes both kinds of snapshot does not show a spurious prefix change.

## Trade-offs and assumptions

- `prefix_hash` values change for snapshots without `content_hash`. Nothing
  stores or compares them across reports; they are only compared within one
  session's turns.
- Hashing the full content costs one SHA-256 per system message per turn,
  which is small next to reading the snapshot.
- Lone surrogates in content are hashed with `surrogatepass` rather than
  raising, so a malformed stored snapshot cannot stop the advisor.
- No producer in the repo is changed; `advisor_demo.py` still omits
  `content_hash` and now gets the full-content hash.

## Tests

`tests/test_advisor_prefix_full_hash.py` (no FastAPI needed): a prompt whose
tail changes after 200 characters is flagged with 4 prefix changes over 5
turns; a stable long prompt is not flagged; the computed hash equals a
`snapshot_context`-style `content_hash`; `prefix_hash` carries no prompt text;
block-list content is hashed whole.
