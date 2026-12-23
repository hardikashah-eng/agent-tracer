# Context snapshots count tool-call turns

Date: 2026-12-21 · Status: implemented · Scope: `backend/context.py`

## Problem

`snapshot_context` serialized each message from its `content` only. An
OpenAI-style assistant turn that calls tools sends `content: None` and puts the
calls in `tool_calls` (or the older `function_call`). Such a turn was recorded as
the string `"null"`: one estimated token, the same `content_hash` for every
tool-call turn, and no record of which tool was called with what arguments.

Effects downstream:

- Prompt token estimates (`estimated_tokens`, efficiency `calls`, peak and
  cumulative totals) undercount every agent loop that uses tool calls; large
  arguments (file writes, patches) vanish.
- `efficiency.analyze` cannot flag `message_modified` when a tool-call turn is
  rewritten between prompts, because both versions read `"null"`.
- Provenance fingerprints and the ablation surrogate cannot tell tool-call
  turns apart.

## Decision

A small `_serialize(msg)` helper builds the text that stands for the message:

1. `content` None → `''` (no text), string → as is, anything else → JSON (as before).
2. If `tool_calls` or `function_call` is present and non-empty, append them as
   JSON (`sort_keys=True`), separated from any text by a newline.

Messages with neither field serialize exactly as before, so their hashes and
estimates do not change.

## Trade-offs and assumptions

- The calls go into the `content` string rather than a new structured field, so
  every existing consumer (efficiency, causal, diagnosis, UI) sees them with no
  change. The cost: the stored `content` of a tool-call turn is JSON text, not
  the original structure.
- A message that sends `content: None` with no calls now hashes as `''` rather
  than `"null"`. Old and new snapshots of such a message will not match by hash.
- Token counts stay a chars/4 heuristic; JSON punctuation slightly overcounts
  relative to a provider tokenizer, which is far closer than the 1-token floor.
- Only the OpenAI field names are handled. Anthropic `tool_use` blocks already
  live inside `content` and were counted before.

## Follow-ups

- `backend/comparison.py` builds a dict key from `payload['step_id']`; a dict or
  list `step_id` raises `TypeError` in session comparison (separate fix).
