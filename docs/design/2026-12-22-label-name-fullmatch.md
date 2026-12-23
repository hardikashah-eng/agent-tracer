# Label names must match the whole string

## Problem

`backend/labels.py` checked label names with `NAME.match(name)` and the pattern
`^[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}$`. In Python, `$` also matches just before a final
newline, so `"correct\n"` passed `validate()`. It was then stored as its own label name,
separate from `correct`: `summarize()` grouped it apart, `list(name='correct')` and
`--name correct` did not return it, and the export carried a name with a newline in it.
The same applied to the API (`POST /api/sessions/{sid}/labels`), which calls `make_label`.

## Change

Drop the anchors and use `NAME.fullmatch(name)`, which matches the whole string and nothing
more. Valid names are unchanged; only names with a trailing `\n` are now rejected, with the
same error message as any other invalid name.

## Alternatives considered

- Keep `match` and switch `$` to `\Z`: equivalent, but `fullmatch` states the intent and
  cannot be undone by a later edit to the pattern.
- Strip the name before validating: would silently merge `"correct\n"` into `correct`, but
  hides malformed client input and differs from how other fields are treated. Rejecting is
  the conservative choice; it can be relaxed later without breaking stored data.

## Data already stored

Labels saved before this fix with a trailing newline in their name stay in the database
and still list, summarise and export under that name. No migration is included.
