# Claude Code import: API failures are failed model calls, not replies from `<synthetic>`

## Problem

Claude Code writes some assistant records itself rather than copying them from the API:

- when a request fails for good (overloaded, rate limited, prompt too long, timeout), it logs an
  assistant record with `"isApiErrorMessage": true`, `message.model` set to `<synthetic>`, zero
  usage and the text `API Error: 529 {...}`;
- after an interrupt it can log a local note such as `No response requested.` with the same
  `<synthetic>` model.

The importer read both as ordinary model replies. A failed request showed up as a successful
`llm.after` from a model named `<synthetic>`, so the overview reported no errors for a run that hit
the API limit, the usage report listed a `<synthetic>` model with zero tokens, and the session's
`metadata.model` could come out as `<synthetic>` (it is the most frequent model whenever errors
outnumber replies, and wins ties by set order otherwise).

## Change

`backend/importers/claude_code.py`:

- `_api_failure(obj, message)` recognises a failed request: `isApiErrorMessage` is set, or the
  model is `<synthetic>` and the text starts with `API Error` or says a usage limit was reached.
  It returns the same payload shape the SDK instrumentation uses for `llm.error` (`error_type`,
  `error`, `success: false`, and `status_code`/`retryable` when the text starts with a three-digit
  HTTP status).
- Such a record becomes `llm.before` + `llm.error`, with a top-level `error` of type `api_error`.
  The call is named after the model of the previous real reply (or the first real reply when the
  failure comes first, or `claude` when there is none), because the request was made to that model.
- Any other `<synthetic>` record is a local note, not a model call, and is skipped.
- Failed calls are left out of the `metadata.model` vote.

## Trade-offs and assumptions

- The model of a failed request is inferred from neighbouring replies; Claude Code does not log it.
  A session that switches model just before a failure would name the earlier model.
- `retryable` follows the SDK instrumentation rule (429 or 5xx). The importer does not know whether
  Claude Code itself retried before giving up; most such records come after its own retries.
- Local notes are dropped. They carry no tokens and no model output; their text is Claude Code's own.
- Session status is unchanged: a run whose last request failed still ends `completed`. Whether that
  should read as failed is a separate decision.
- Usage-limit messages (`Claude AI usage limit reached|...`, `5-hour limit reached ...`) are matched on
  the words `limit reached`; a future wording without them would be dropped as a local note. Any
  other `<synthetic>` text is assumed to be a local note.
