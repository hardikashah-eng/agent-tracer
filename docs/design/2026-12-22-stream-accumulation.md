# Sum up streamed calls the way the provider means them

Date: 2026-12-22

## Problem

`StreamState` in `backend/instrument/extract.py` rebuilds a call's result from its stream.
Three of its assumptions did not hold:

1. **Anthropic usage.** It read only `output_tokens` from `message_delta`. That usage is
   cumulative, and the API may also put `input_tokens`, `cache_read_input_tokens` and
   `cache_creation_input_tokens` there (they grow when server tools such as web search run
   inside one call; the Python SDK's own stream accumulator copies each of them over the
   `message_start` value when present). Those counts were dropped, so input and cache tokens
   were undercounted, or reported as 0 when `message_start` carried no usage.
2. **OpenAI chat, `n>1`.** Chunks for every choice arrive interleaved. Their text was joined
   into one string, all their tool calls were listed together, and `finish_reason` came from
   whichever choice finished last. A non-streamed call reports only the first choice.
3. **Repeated tool-call names.** OpenAI sends a tool call's name only in its first delta; some
   OpenAI-compatible servers repeat it in every delta. Each repeat was recorded as another
   call, so one `get_weather` call showed up as three.

## Change

- Anthropic: keep the raw counts, let each count `message_delta` carries replace the
  `message_start` one, and normalise once (`normalize_usage`), so totals and the
  cached/uncached split stay consistent.
- OpenAI chat: keep state per `choice.index` (missing index reads as 0) and report the lowest
  index, matching the non-streamed extractor.
- Within a choice, one tool call is the deltas sharing a tool-call `index` (or `id` when there
  is no index); its name is set once. Deltas with neither stay separate calls, as before.

## Trade-offs and assumptions

- With `n>1` the other choices' text and tool calls are not recorded, the same as for
  non-streamed calls. Usage still covers all choices, because the API reports it per call.
- A name that a server streams in fragments would keep only its first fragment. No known
  server does that; OpenAI never does.
- When neither `message_start` nor `message_delta` carries an input count, input stays 0,
  as before.
