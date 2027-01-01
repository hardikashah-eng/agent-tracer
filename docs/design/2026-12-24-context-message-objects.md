# snapshot_context() accepts provider message objects

Date: 2026-12-24 · Status: proposed · Scope: `backend/context.py`

## Problem

`snapshot_context(tracer, session, label, messages, ...)` is the documented way to record the
prompt a harness is about to send (README "Context", docs/GETTING_STARTED.md §7). It read every
message with `msg.get(...)`, so it only worked when each message was a dict.

OpenAI's tool-calling loop appends the returned message object to the history it sends next:

```python
messages.append(completion.choices[0].message)   # a ChatCompletionMessage (pydantic model)
snapshot_context(tracer, session, 'planner', messages)
```

That object has no `.get`, so the call raised
`AttributeError: 'ChatCompletionMessage' object has no attribute 'get'`. The snapshot was lost
and, because the call sits inside the harness's own loop, the agent run failed with it.

## Change

Each message is turned into a mapping before it is read (`_as_message`):

1. a dict or other `Mapping` is used as it is (the old path, byte-for-byte the same output);
2. an object with `model_dump()` (pydantic v2: OpenAI, Anthropic and most SDK types) is read with
   `model_dump(mode='json', exclude_none=True)`, falling back to `model_dump()` when the method
   takes no options;
3. an object with `to_dict()` is read with it;
4. anything else raises `TypeError` naming the message index and type, instead of an
   `AttributeError` from deep inside the loop.

`exclude_none=True` matters for assistant tool-call turns: `content` is `None` there, and reading
it as JSON `null` would store the text "null" for that message.

The caller's objects are only read, never changed.

## Trade-offs and assumptions

- `model_dump()` is taken as the message's wire form. That holds for the OpenAI and Anthropic SDK
  message types; a model whose fields differ from the provider's message keys (for example
  LangChain's `type` instead of `role`) is recorded with role `unknown`. Mapping framework
  message classes is out of scope.
- Tool calls on such a turn are still not counted in the estimate; open PR #75 adds that for
  dict messages, and it then covers object messages too, since they arrive as dicts.
- The normalisation runs as its own line before the loop so it does not overlap #75's edits.

## Tests

`tests/test_context_message_objects.py` (no FastAPI or SDK needed; pydantic models stand in for
the SDK types): an object message is recorded exactly like the equivalent dict, a tool-call turn
with `content: None` does not crash or store "null", the object is left unchanged, `to_dict()`
objects work, an unreadable message gives a clear `TypeError`, dict messages are unchanged. Five of
the six fail on main.
