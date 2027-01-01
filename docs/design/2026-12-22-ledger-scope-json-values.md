# Savings-ledger scopes match JSON metadata values

Date: 2026-12-22 · Status: implemented · Module: `backend/advisor/metrics.py` (`in_scope`)

## Problem

A savings-ledger entry carries a `scope`, a metadata filter that picks which sessions count
before and after a change. Scopes are always strings: the CLI takes `--scope KEY=VALUE` and
the API model is `dict[str, str]`. Session metadata is JSON, so values can be booleans,
numbers or null.

`in_scope` compared `str(meta.get(k)) == str(v)`. Two user-visible effects:

1. `--scope canary=true` never matched a session tagged `{"canary": true}`, because
   `str(True)` is `"True"`. The baseline and the after-window were both empty, so the entry
   stayed `awaiting_data` forever, with no error.
2. `--scope region=None` matched every session *without* a `region` key, because
   `str(None)` is `"None"`.

Metadata that is not an object (for example a list from a hand-written session file) raised
`AttributeError` instead of being out of scope.

## Decision

A metadata value matches a scope value when any of its text forms match: the string itself
for strings; otherwise both `str(value)` and `json.dumps(value)`. So `true` matches `"true"`
(JSON, what people type) and `"True"` (what any existing entry built from Python's `str`
would hold). A session that lacks the scoped key is out of scope. Non-object metadata is
treated as empty.

## Trade-offs

- Number forms are not normalised further: `2.0` matches `"2.0"`, not `"2"`. Matching
  numerically would need type guessing on the scope side; JSON text is predictable.
- Missing-key sessions no longer match the literal string `"None"`. Anyone relying on that to
  mean "key absent" loses it; there was no documented way to ask for that. A JSON `null`
  value still matches `"null"` (and `"None"`).
- Matching is case-sensitive for strings, as before.
