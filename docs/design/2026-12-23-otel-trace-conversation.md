# Harness Advisor: keep a partially labelled OTel trace in one session

Date: 2026-12-23 · Scope: `backend/advisor/otel.py` (`spans_to_sessions`) · Status: proposed

## Problem

`spans_to_sessions` keys each span by its own `gen_ai.conversation.id` (or
OpenInference `session.id`) and falls back to its `traceId`. Instrumentations
often set the conversation id on some spans only: Agent Tracer's own OTLP export
puts it on the root `invoke_agent` span alone, and agent frameworks commonly set
it on the agent or chat span but not on tool spans. One trace then becomes two
sessions (one keyed by the conversation id, one by the trace id), so the advisor
reports the wrong session count, splits turn and tool counts, and runs per-session
detectors (loops, retries, cache ratio) on halves of one run. Round-tripping Agent
Tracer's own export also loses the session id: the run comes back keyed by a hex
trace id.

## Change

A pre-pass, `_with_trace_conversations`, runs before grouping. For a span with no
conversation id it uses, in order:

1. the conversation id of its nearest ancestor (`parentSpanId` chain in the same trace);
2. the trace's conversation id, when every span in the trace that carries one agrees;
3. nothing: the span keeps its `traceId` key, as before.

So a trace that genuinely covers several conversations stays split by
conversation, and its unclaimed spans keep the trace key. Spans with no `traceId`
are left alone. The pre-pass adds the id to a copy of the span's attributes; the
caller's export is not modified. The grouping line itself is unchanged.

## Trade-offs and assumptions

- `gen_ai.conversation.id` and `session.id` are treated as one namespace, as the
  existing grouping already does; a trace with a conversation id on one span and a
  different `session.id` on another counts as two conversations.
- Ancestor lookup only sees spans in the same export. A child whose parent is in
  another file falls back to rule 2.
- The pre-pass materialises the span list (two passes); exports are already held
  in memory as JSON, so this adds no new limit.
- Session ids change for affected inputs (from a hex trace id to the conversation
  id). That is the intent, but saved advisor outputs keyed by the old id will not
  line up with new runs.

## Tests

`tests/test_advisor_otel_conversation_grouping.py`: partial labels on earlier or
later spans, the `session.id` alias, several conversations in one trace via
ancestors, other traces and traceless spans untouched, input not mutated, advisor
session count, and a round trip of two exported sessions keeping their ids.
