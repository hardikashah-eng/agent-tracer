# Evidence pack validator: `$` ends the string, as in ECMA-262

Date: 2026-12-22 · Status: proposed · Area: `backend/evidence/validator.py`

## Problem

JSON Schema `pattern` uses ECMA-262 regular expressions. There, `$` (without the `m` flag) matches
only at the end of the string. The bundled validator ran schema patterns with Python's `re`, where
`$` also matches just before a final `\n`. The same was true of the `date-time` format regex.

So `validate_pack` (and `python -m backend.evidence validate`) accepted packs that every ECMA-262
based validator rejects, for example:

- `"schema_version": "0.1\n"`: passes the version pattern, and because `"0.1\n"` is not a key of
  `RELEASED_SCHEMAS`, the `schema_sha256` pin check is skipped too;
- `"head_commit": "<40 hex>\n"`, `"pack_id": "...\n"`;
- `"created_at": "...Z\n"`: passes `format: date-time`; on `started_at`/`ended_at` the order check
  then silently skips the pair, because `fromisoformat` cannot read the value.

## Change

- `ecma_to_python(pattern)` rewrites each unescaped `$` outside a character class as `\Z`
  (Python's end-of-string anchor). `_regex`, which compiles every `pattern` and
  `patternProperties` key, uses it.
- `_DATE_TIME` ends in `\Z` instead of `$`.

The schema file is unchanged, so `SCHEMA_SHA256` does not move.

## Trade-offs and assumptions

- Only `$` is translated. Other ECMA-262 vs Python differences (`\d`/`\w` Unicode classes, `\s`
  and U+FEFF, `[]` and `[^]`) do not occur in the v0 schema, whose patterns stick to ASCII
  classes. A full ECMA-262 translator is not worth it for this subset.
- The class tracker follows Python's class syntax (a leading `]` is a member), so a `$` it leaves
  alone is one Python also reads as a literal.
- Python's `jsonschema` package uses `re.search` too and shares the old behaviour, so the
  cross-check test cannot see this difference; it only compares the sample packs, which have no
  trailing newlines.
- Stricter validation: a pack sealed with such a value by an older build now fails. That pack was
  already invalid under the schema.

## Follow-ups

- `backend/labels.py` `NAME` uses `re.match(...$)`, so a label name `"correct\n"` is accepted
  (left alone here; an open PR edits that file).
