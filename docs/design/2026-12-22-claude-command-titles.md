# Readable goals and titles for Claude Code sessions that start with a command

## Problem

Claude Code logs a typed slash command as a user record whose text is markup, for example
`<command-name>/init</command-name> <command-message>init</command-message> <command-args></command-args>`
(newer versions put `<command-message>` first). These records are not flagged `isMeta`, so the
importer took the markup as the session goal: the session list showed a title like
`<command-name>/init</command-name>` and the `agent.start` goal carried the same markup. Local
commands such as `/model` or `/cost` are worse: they send nothing to the model, yet their markup
became the goal of the session that followed. Bash-mode input (`<bash-input>git status</bash-input>`)
had the same problem.

## Change

`claude_code.parse` now passes its goal through `_goal()` before it is used for `agent.start` and
`metadata.title`:

- A plain-text goal is returned unchanged (also when it merely mentions the tags mid-text).
- Command markup becomes the line the user typed: `/init`, `/review PR 42`, `!git status`.
- A local command, recognised by the very next user record being its output
  (`<local-command-stdout>`, `<local-command-stderr>`, `<bash-stdout>`, `<bash-stderr>`), gives
  way to the first real prompt after it. If no prompt follows, the first command line is the goal.
- An output record alone never becomes the goal.

The helpers live at the end of `backend/importers/claude_code.py`, and the only change inside
`parse()` is one line before the goal is used, so the edit stays clear of the hunks in open PRs
#65, #89 and #98, which rewrite the user-record branch of the loop.

## Trade-offs and assumptions

- The goal is read back from the `user.message` events (previews of 2000 characters), not from a
  new list built inside the loop. That keeps the loop untouched, at the cost that command
  arguments longer than 2000 characters lose their arguments in the title.
- "Local command" is inferred from the next user record being output markup. A prompt command
  (`/init`, custom commands) has no such record, so it stays the goal, which is what the session
  worked on.
- The bash-mode tag names (`<bash-input>`, `<bash-stdout>`, `<bash-stderr>`) follow Claude Code's
  current logs; if they change, those records simply keep today's behaviour.
- The `user.message` events still carry the raw markup text; only the goal and title change.

## Follow-ups

- Render command markup in `user.message` events too, once #65 (which rewrites that code) lands.
