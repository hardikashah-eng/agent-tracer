# Gemini CLI and Cursor fixtures

Every file here is **synthetic**: hand-written for agent-tracer's importer tests in the
shapes the tools write (see docs/design/2026-12-21-cursor-gemini-importers.md for sources).
No real sessions, prompts, paths or keys. The `sk-proj-FAKE...` value in
`gemini_session.jsonl` is a made-up string that exists to test redaction.

| File | Shape |
| --- | --- |
| `gemini_session.jsonl` | Gemini CLI session recording (`~/.gemini/tmp/<project>/chats/session-*.jsonl`) with re-appended messages, `$set`, `$patch` and one malformed line |
| `checkpoint-refactor.json` | Gemini CLI `/chat save refactor` checkpoint (Gemini API `history`) |
| `gemini_stream.jsonl` | `gemini -p ... --output-format stream-json` |
| `cursor_stream.jsonl` | `cursor-agent -p ... --output-format stream-json` |

The Cursor IDE store (`state.vscdb`) is built in the tests with `sqlite3`, not checked in.
