# Cut search_events excerpts around the real match

Date: 2026-12-22 · Scope: `backend/trace_mcp.py` (`search_events`)

## Problem

`search_events` finds a query case-insensitively with `text.lower().find(needle)` and then cuts
the excerpt from `text` with that index. The two strings are not always the same length:
`'İ'` (U+0130) lower-cases to `'i'` plus a combining dot, two code points. Every such character
before the match moves the excerpt one place to the right, so a trace with a Turkish path, name
or log line can return an excerpt that does not contain the match at all. The end of the
excerpt also used `len(query)`, which is wrong when the query itself holds such a character.

## Change

A small helper, `_find_lowered(text, needle)`, searches `text.lower()` as before and maps the
hit back to indices in `text`: it lists, for each code point of the lowered string, the
character of `text` it came from, and returns the original start and end. The excerpt is
`text[start - 80 : end + 80]`, so it keeps 80 characters of context either side of the real
match, in the trace's own case.

The match rule is unchanged: still `str.lower()` and substring search, so the set of matching
events and the `total` count are the same as before. Only the excerpt moves.

## Trade-offs and assumptions

- Offset map rather than `casefold()`: casefold would also match `ß` against `ss`, which changes
  what counts as a match. That is a behaviour change worth its own decision, not part of a bug fix.
- The per-character lengths come from `ch.lower()` and the content from `text.lower()`. Python's
  only context-sensitive lower mapping (Greek final sigma) is one code point either way, so the
  lengths agree. If they ever did not, the helper falls back to the old indices rather than fail.
- The map is built only for events that match and costs one list per matching event; search is
  already linear in the payload size.

## Tests

`tests/test_trace_mcp_search_excerpt.py` (no FastAPI import): four tests fail on main
(match missing from excerpt, wrong context width, query with `İ`, end-to-end through the SQLite
reader); two guard ASCII and final-sigma behaviour.
