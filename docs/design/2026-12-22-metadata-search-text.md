# Match metadata search as typed

Date: 2026-12-22 · Status: proposed · Area: `backend/overview.py`, `backend/trace_mcp.py`

## Problem

The session overview query (`GET /api/overview?q=`, `python -m backend.overview -q`) and the
trace MCP `list_sessions` filter (`metadata_contains`) searched metadata in
`json.dumps(metadata)`. That string uses `ensure_ascii=True` and JSON escapes, so:

- non-ASCII values never matched: `{"project": "感知-planner"}` is stored as
  `"\u611f\u77e5-planner"`, so searching `感知` (or `José`, `été`) found nothing;
- values with a backslash or a double quote never matched as typed: `C:\work\agent` is
  `C:\\work\\agent` in JSON, and `say "hi"` is `say \"hi\"`;
- escape text matched by accident: searching `u611f` found the session above.

The goal, model, tool and error parts of the overview query were already plain strings, so only
metadata was affected.

## Change

- New `overview.metadata_text(metadata)`: the metadata as JSON with `ensure_ascii=False`,
  then every key and every scalar value on its own line, as written. Nested dicts and lists
  are walked.
- The overview query and the trace MCP filter both search that text (still case-insensitive).

## Decisions

- **Keep the JSON form in the searched text.** Queries that relied on JSON syntax, such as
  `"branch": "main"`, still match, so the change only adds matches for typed values and drops
  matches on `\uXXXX` escape text.
- **One helper, imported by the trace MCP server.** `backend.overview` is standard library
  only, like the MCP server, so the "standard library only" note still holds.
- `None` values add nothing; booleans appear as both `true` (JSON) and `True`.

## Limits and follow-ups

- The JSON part still escapes backslashes, so a query of `\\work` (two backslashes) also
  matches a value `C:\work`. Harmless, and dropping the JSON part would break JSON-syntax
  queries.
- `trace_mcp.search_events` already dumps payloads with `ensure_ascii=False`; open PR #90
  owns its excerpt code.
