# Evidence Pack: Claude Code recorder via hooks

## Problem

Evidence Pack schema v0 (#34) defines where a coding agent's prompts, tool calls, edits in order
and test runs go, but nothing writes them yet. The Claude Code importer (#22) reads transcripts
after the fact; a transcript is written asynchronously, keeps full prompt and file text, and does
not tie a file's state to the tool call that changed it. A reviewer asking "which tool call made
this edit, and did the tests run after the last one?" still has to reconstruct the answer by hand.

## Backlog item and goal

- **TRC-25 (P0, ~3 days)**, roadmap "Jan: Evidence Pack v0": *Evidence Pack: Claude Code recorder
  via hooks (prompts, tool calls, edit order, tests after the last edit).*
  - Verification: hook fixtures; a recorded session replays the same edit order.
  - Validation: a real Claude Code session on an open ROS 2 repository is captured with every edit
    tied to its tool call (steps below; it needs a person with Claude Code).
- Product goal: agent-tracer as the best tracing and analysis tool for developers, on laptops or in
  the cloud. Recording is one settings block and works on a laptop with nothing running; the pack
  is the part that leaves the laptop.

## Goals

- A hook command that records `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`,
  `PostToolUseFailure`, `PermissionDenied`, `Stop`, `SubagentStop` and `SessionEnd` into one
  append-only log per session, safe under concurrent hooks, that can never block or fail the
  session.
- Hashes and paths by default; text only on an explicit opt-in; never anything from the
  environment.
- A builder that turns the log into a sealed pack that validates against the pinned schema v0:
  prompts, tool calls, edits tied to their call by `seq` and `call_id`, recorded test runs with
  exit status, and whether tests ran after the last edit.
- A replay that re-derives the edit order from the log, checks a pack against it, and, with
  recorded text and a starting checkout, re-applies the edits and checks every file hash.
- CLI under `agent-tracer evidence`: `hook`, `install-hooks` (prints, never writes), `build`,
  `replay`.

## Non-goals

- Requirement IDs from commits and PR text (TRC-26), the full check set including test tampering
  (TRC-27), signatures and hash chains (TRC-28). The `TESTS-AFTER-LAST-EDIT` check here is the
  one the recorder can compute alone.
- Writing `settings.json` for the user, a UI for packs, uploading anything.
- Recording edits made by Bash commands as edits (they are detected, not attributed).
- Other agents' hooks (Codex, Cursor); the log format is Claude Code's.

## Hook facts used

From the Claude Code hooks reference, https://code.claude.com/docs/en/hooks (read 2026-12-21):

| Fact | Status |
|---|---|
| Event names above; `PostToolUse` fires after a tool call succeeds, `PostToolUseFailure` after it fails; `PermissionDenied` after a denial (no `PostToolUseFailure` then) | documented |
| Every event gets `session_id`, `transcript_path`, `cwd`, `hook_event_name`; `permission_mode` on most; `prompt_id` after the first prompt; `agent_id`, `agent_type` inside subagents | documented |
| `UserPromptSubmit.prompt`; `SessionStart.source` (`startup`, `resume`, `clear`, `compact`, `fork`) and optional `model`; `SessionEnd.reason`; `Stop`/`SubagentStop.stop_hook_active` | documented |
| Tool events: `tool_name`, `tool_input`, `tool_use_id`; `PostToolUse.tool_response`, `duration_ms`; `PostToolUseFailure.error`, `is_interrupt` | documented |
| `Write` input `file_path`, `content`; `Edit` input `file_path`, `old_string`, `new_string`, `replace_all`; file paths are absolute; `Bash` input `command`, `run_in_background` | documented |
| A failed Bash call's `error` starts with `Exit code N` | documented as the line to key on, rest is display text |
| `PostToolUse` hooks from managed settings can also see failed calls, with `tool_response` as the error string | documented; handled by reading `Exit code N` |
| `PostToolUse` fires concurrently for parallel tool calls | documented |
| Exit 0 = success; exit 2 blocks on some events; other codes are non-blocking errors; stdout may be read as JSON output | documented |
| Default timeouts (600 s command hooks; `UserPromptSubmit` 30 s; `SessionEnd` hooks share 1.5 s unless a per-hook `timeout` raises it) | documented |
| Bash `tool_response.interrupted` | documented as a field of the Bash result object |
| `MultiEdit` (`edits[]`) and `NotebookEdit` (`notebook_path`, `new_source`) inputs | **not in the reference's tool_input tables**; handled best effort |
| Claude Code runs a file edit to completion before it starts a later tool call that writes or runs a command | **not documented**; assumed, and the builder reports when the log contradicts it |

The recorder keeps this mapping in one table, `HOOK_FIELDS` in `backend/evidence/recorder.py`, so
a change in the reference is one edit.

## Design

**Log, not database.** Each event becomes one JSON line in
`~/.agent-tracer/evidence/claude-code/<session id>.jsonl` (session IDs become safe file names,
with a hash suffix when characters were replaced). A line holds `v` (log version), `recorded_at`
(UTC, microseconds), `event`, IDs, and the event's facts:

- prompts as `prompt_sha256` and `prompt_chars`;
- tool calls as `tool`, `input_sha256`, `output_sha256` or `error_sha256`, `status`, `exit_code`,
  `interrupted`, `duration_ms`;
- file tools as `path` (relative to the session directory when inside it), `before` and `after`
  file state (`exists`, `sha256`), and `hunks` (`old_sha256`, `new_sha256`, line counts);
- Bash as `command` with secrets masked by `backend.redact`, and `background`.

The hook hashes the edited file itself in `PreToolUse` and `PostToolUse`. Claude Code waits for
`PreToolUse` hooks before it runs the tool, so the two hashes bracket the tool's change. Chained
per file, they also expose changes nobody recorded: an edit whose before-hash differs from the
previous edit's after-hash means something else (a `sed` in Bash, an editor) touched the file in
between.

**Never in the way.** The hook prints nothing on stdout (Claude Code parses stdout as hook
output), returns 0 from every path including a bad option, writes one line of reason to stderr,
reads at most 64 MiB of input, hashes files up to 32 MiB, and arms a 5 s `SIGALRM` on POSIX so a
stuck filesystem cannot hold the session. `install-hooks` suggests a 10 s timeout per hook
(5 s for `SessionEnd`, which also raises that event's 1.5 s budget). Hooks are synchronous on
purpose: `async: true` would let a later event's line land before an earlier one.

**Atomic appends.** `os.open(O_WRONLY|O_APPEND|O_CREAT, 0o600)`, an advisory `flock` (waited
for up to 2 s, then the write goes ahead on `O_APPEND` alone), one `os.write` loop for the whole
line, unlock, close. Lines are far larger than `PIPE_BUF` when content is kept, so the lock, not
the write size, is what keeps them whole. Windows has no `fcntl`; there the hook relies on
`O_APPEND`.

**Ordering.** The builder walks the log in file order. A prompt takes the next `seq` at its
`UserPromptSubmit`; a tool call takes the next `seq` at its first record (normally
`PreToolUse`), and a subagent's prompt takes the one after its `Agent` call. Completions are
matched by `tool_use_id`. An edit and a test run share their call's `seq` (schema v0 allows this
for edits and verification). So the pack's own rule holds: the last edit is the highest
`edits[].seq`, and a run verifies it when its `seq` is higher. When a later call's `PreToolUse`
is logged before an earlier edit's `PostToolUse`, the order is ambiguous and `limitations` says
so.

**Test runs.** A Bash command is split on `&&`, `||`, `;`, `|` and newlines; each segment is
stripped of `VAR=value`, `timeout N`, `uv run`, `poetry run`, `npx` and similar prefixes, then
matched at its start against runner patterns (pytest, unittest, tox/nox, npm/pnpm/yarn/bun test,
jest/vitest/mocha, go, cargo, ctest, colcon, catkin, `launch_test`, bazel, make, Maven, Gradle,
dotnet, rspec, phpunit, swift). Matching at the start keeps `pip install pytest` and
`git commit -m "pytest"` out. User patterns are regexes searched anywhere. Exit 0 and not
interrupted is a pass; a pipeline or `|| true` marks the run `x-exit_status_may_be_masked`;
background runs are left out with a limitation line, since their result is not in the hook.

**Pack.** Required fields come from git in the session directory (or flags): `repository`
(origin URL without `user:token@`), `head_commit`, `branch`. `pack_id` is
`claude-code-<hash of session id>-<hash of log>`; with `--created-at` the same log gives the same
bytes. The pack is sealed with `with_digest` (`agent-tracer-c14n-v0`) and validated against the
pinned schema before it is written. Producer data the schema does not name goes in `x-` fields
(`x-hunks`, `x-before_sha256`, `x-after_sha256`, `x-exit_code`, `x-tests_after_last_edit`), so
no schema change and no pin move were needed.

**Replay.** `replay_log` re-derives `(seq, path, tool, call_id, operation)` from the log, reports
hash-chain breaks, compares with a pack's `trajectory.edits`, and with `--root` applies each
recorded hunk in memory (`Write` replaces, `Edit` replaces the first occurrence or all) and
compares the result's SHA-256 with the recorded after-hash. It never writes under `--root`.

## Architecture

```mermaid
flowchart LR
    subgraph cc["Claude Code session"]
        ev["SessionStart, UserPromptSubmit,<br/>PreToolUse, PostToolUse, PostToolUseFailure,<br/>PermissionDenied, Stop, SubagentStop, SessionEnd"]
    end
    ev -- "JSON on stdin" --> hook["agent-tracer evidence hook<br/>recorder.py: hash, mask, exit 0"]
    hook -- "flock + O_APPEND" --> log[("~/.agent-tracer/evidence/<br/>claude-code/&lt;session&gt;.jsonl")]
    fs[("working tree")] -. "before/after SHA-256" .-> hook
    log --> build["evidence build<br/>builder.py: seq, edits, test runs"]
    git[("git: repository, HEAD, branch")] --> build
    build --> seal["with_digest + validate_pack<br/>(pinned schema v0)"]
    seal --> pack[("pack.json")]
    log --> replay["evidence replay<br/>order, hash chain, content replay"]
    pack --> replay
    start[("checkout at start")] -. "--root" .-> replay
```

Code:

- `backend/evidence/recorder.py` — hook input to log record, `HOOK_FIELDS`, atomic append,
  `run_hook`, `hook_settings`.
- `backend/evidence/builder.py` — `collect`, `edits_of`, `verification_of`, test patterns,
  `build_pack`/`build_from_log`, `ran_tests_after_last_edit`, `git_info`, `replay_log`.
- `backend/evidence/__main__.py` — `hook`, `install-hooks`, `build`, `replay` next to `validate`,
  `schema`, `digest`.
- `tests/fixtures/claude_code_hooks/` — one input per event type, shaped like the reference's
  examples.

## Alternatives

- **Import the transcript** (`~/.claude/projects/*.jsonl`) instead of hooks. No setup, and #22
  already parses it, but the transcript is written asynchronously, holds full text, says nothing
  about file state around an edit, and its format is not a documented interface. Hooks are.
- **Send events to the running agent-tracer server** (HTTP hooks). Live view for free, but the
  session would depend on a server being up, and a failed POST would lose evidence. A local file
  works on a laptop with nothing running; importing logs into the trace store is a follow-up.
- **Assign `seq` in the hook** with a counter file. Needs a read-modify-write under the lock and
  breaks if a line is lost; line order under the lock already is the order.
- **One `PostToolUse` matcher on `Edit|Write` plus `Bash`.** Fewer hook runs, but tool calls,
  denials and subagents would be missing from the trajectory, and the overhead of one Python start
  per tool call is small next to a model turn.
- **`git diff` at `Stop`** to find edits. Catches Bash edits too, but cannot tie a change to a tool
  call or order changes within a turn. The before/after hash chain flags those changes instead.
- **Record content by default.** Makes replay always possible, but puts prompts and source text
  in a file that is easy to share by mistake. Hashes by default, text on opt-in, text in the pack
  only on a second opt-in.

## Testing

`tests/test_evidence_claude_code.py` (93 tests, no FastAPI needed):

- Hook fixtures: one per event type (14 files), each recorded with the expected fields; the
  mapping table covers every installed event.
- Privacy: prompts, errors, subagent prompts and edit text are hashes by default; opt-in text is
  masked and still hashed from the original; an `sk-ant-` key in a command is masked; an
  environment variable's value never reaches the log; the log file is `0600`.
- Never in the way: malformed input (bad JSON, arrays, strings, empty, invalid UTF-8, no or empty
  `session_id`), oversize input, an internal exception, an unwritable directory, a stuck write
  (cut off by the alarm), an unknown option, and a real subprocess on garbage all exit 0 with
  nothing on stdout.
- Concurrency: 6 processes and 6 threads append 40 lines of 20 KB each; every line parses and each
  writer's lines stay in order.
- Recorded session on a small ROS 2-shaped workspace (`Session` drives the hook and changes real
  files between `PreToolUse` and `PostToolUse`): the pack validates against the pinned schema and
  its digest matches; tool calls, statuses and edit order are as performed; every edit's `seq` and
  `call_id` point at the tool call that made it; before/after hashes chain and match the files.
- Replay: the log's order matches the pack; a reversed pack is caught; content replay from the
  starting copy gives `ok` for every edit; a wrong starting tree gives `mismatch`; a log without
  text gives `skipped`.
- Tests after the last edit: true, false (edit after tests), failed run, masked run (`warn`), no
  edits (`not_run`, `None`).
- Bash edits between recorded edits are flagged; failed and denied calls make no edit; subagent
  prompts and unpaired completions get their own `seq`; resumed sessions and damaged lines are
  declared in `complete` and `limitations`; background test runs are left out.
- Test patterns: 19 commands (ROS 2 `colcon test`, `launch_test`, pytest via `uv run`, go, cargo,
  bazel, make, Gradle, and look-alikes that must not match), custom patterns, masked exit status.
- Git: `user:token@` stripped from the remote; `build` reads repository, HEAD and branch from a
  real repository; a missing head commit exits 2; `install-hooks` prints valid JSON with every
  event and writes nothing.
- Docs: this file and the evidence-pack section exist and name every hook event.

## Validation (needs a person with Claude Code)

1. Check out an open ROS 2 repository, e.g. `git clone https://github.com/ros-navigation/navigation2`
   (or `ros2/demos` for a smaller one), and note `git rev-parse HEAD`.
2. In that checkout: `agent-tracer evidence install-hooks --with-content > /tmp/hooks.json`, and
   merge its `hooks` block into `.claude/settings.local.json` (create the file if needed; keep
   existing hooks). Run `/hooks` in Claude Code to confirm the nine events are listed.
3. Copy the checkout to `/tmp/start` (the starting state for content replay).
4. Start `claude` in the checkout and ask for a small change that needs two or more edits and a
   test run, for example "add a parameter check to `nav2_util::declare_parameter_if_not_declared`
   and run `colcon test --packages-select nav2_util`".
5. Exit Claude Code, then:
   `agent-tracer evidence build ~/.agent-tracer/evidence/claude-code/<session>.jsonl -o pack.json`
   and `agent-tracer evidence validate pack.json` (expect exit 0).
6. `agent-tracer evidence replay ~/.agent-tracer/evidence/claude-code/<session>.jsonl --pack pack.json --root /tmp/start`
   (expect "pack edit order: matches the log" and `ok` per edit).
7. Check: every `trajectory.edits[]` entry has a `call_id` that appears in `tool_calls[]` with the
   same `seq` and tool; the edit list matches what the session did (compare with `git diff
   --stat`); `verification[]` holds the `colcon test` run with the right `passed`;
   `checks[0].status` is what you expect; `limitations` mentions any Bash edits; no prompt text
   is in `pack.json` (`grep` a word from your prompt).
8. Record the Claude Code version (`claude --version`) and any field that differed from the table
   above; update `HOOK_FIELDS` if so.

## Risks

- **Privacy.** Paths, masked Bash commands and hashes still say a lot; short prompts can be
  guessed from their hash. The log stays on the machine (`0600`, under `~/.agent-tracer`);
  `--with-content` and `--include-content` are separate opt-ins; masking is pattern-based and can
  miss a secret in a command. Paths outside the session directory stay absolute (they may contain a
  user name) because an edit outside the repository is itself evidence.
- **Hook interface drift.** Field names come from the current reference; `MultiEdit` and
  `NotebookEdit` are not in it. Unknown events are still logged; missing fields degrade to
  `unknown` status or a skipped edit rather than a crash.
- **Ordering assumption.** If Claude Code ever overlaps file edits with later write or shell calls,
  `seq` follows issue order; the builder detects and declares it.
- **Hook overhead.** One Python start per event (roughly 50–100 ms) on each tool call. Acceptable
  next to a model turn; a compiled or long-lived recorder is a follow-up if users notice.
- **Missed events.** A hook killed by its timeout or a crash loses that line; a lost `PostToolUse`
  turns an edit into an `unknown` call with no edit, which the tests-after-last-edit check cannot
  see. `complete` covers only the start of the session.
- **Test detection.** Patterns can miss custom runners (use `--test-pattern`) and can be fooled by
  a script named like a runner; `source: recorded` says the command ran, not what it covered.

## Follow-ups

- **TRC-26**: fill `requirements[]` and `trace_links[]` from commit messages and PR text; tie
  edits to requirement IDs found in hunks when text is recorded.
- **TRC-27**: move `TESTS-AFTER-LAST-EDIT` into the check engine next to traceability and test
  tampering (edits to `is_test` files after a failing run, deleted assertions), reading the
  pack's `x-before_sha256`/`x-after_sha256` chain for unrecorded changes.
- **TRC-28**: sign the pack and chain it (`integrity.previous_pack_sha256`) per session or PR; a
  hash chain inside the log itself would make line loss detectable.
- Import hook logs into the trace store so recorded sessions open in the debugger next to imported
  transcripts.
- `configuration_sha256` from the session's settings and allowed tools; the Claude Code version
  (not in hook input today).
- Attribute Bash edits using `tool_response.bashEditDiff` (documented as beta) when present.
