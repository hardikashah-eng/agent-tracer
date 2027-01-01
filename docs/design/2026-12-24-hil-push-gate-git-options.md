# HIL push gate: see `git push` behind git's own options

Date: 2026-12-24 · Area: `backend/hil/hook.py` (`PUSH`, `_wants_push`)

## Problem

The Claude Code `PreToolUse` hook (`python -m backend.hil.hook pretool`) blocks pushes until HIL
clears the change. It recognised a push with the pattern `\bgit\s+push\b`, so only the literal
`git push` counted. Git accepts its own options before the subcommand, and agents use them all
the time because each Bash call may start in another directory:

| Command | Before | After |
|---|---|---|
| `git push origin feature` | blocked | blocked |
| `git -C /work/app push origin feature` | **allowed** | blocked |
| `git -c credential.helper= push` | **allowed** | blocked |
| `git --git-dir=/w/.git --work-tree=/w push` | **allowed** | blocked |
| `git --no-pager push`, `git -P push` | **allowed** | blocked |
| `git -C push status`, `git log -C push` | allowed | allowed |

`docs/HIL_AGENT_LOOP.md` says the push "stays blocked; there is no limit", so a change that
still needed HIL (or had failed it) could reach the remote with no message at all.

## Change

`PUSH` now allows any run of git's global options between `git` and `push`:

- `-C <path>` and `-c <name>=<value>` (arguments may be quoted, `"my repo"`);
- `--git-dir`, `--work-tree`, `--namespace`, `--super-prefix`, `--config-env`, `--attr-source`
  with `=value` or a separate value;
- any other `--long-option[=value]` (`--no-pager`, `--bare`, `--literal-pathspecs`...);
- `-p` / `-P`.

The `gh pr ...` and `gh api ... pulls` alternatives and the MCP tool-name check are unchanged.

## Trade-offs and assumptions

- Still a pattern, not a shell parser. Pushes hidden behind aliases (`git p`), variables
  (`$GIT push`), `xargs`, `sh -c "..."` strings built at run time, or other tools (`hub`, a
  script) are not seen. The gate catches the ordinary spellings an agent writes; it is not a
  security boundary against an agent that tries to evade it.
- A generic `--option` before `push` counts as a git option, so `git --help push` is now
  treated as a push while HIL is pending. Rare, and failing closed is the gate's stated policy.
- Option arguments stop at whitespace (unless quoted) and at `;`, `&`, `|`, so an option cannot
  swallow the next command in a chain.
- The pattern stays linear on long inputs (each argument character is matched one way); a
  20 000-character option argument is checked in milliseconds.

## Follow-ups (not in this change)

- The `gh api ... pulls` alternative also blocks read-only calls such as
  `gh api repos/o/r/pulls/12/comments` (a GET), while the docs promise to block only
  PR-creating `gh api` calls. Telling reads from writes needs `-X/--method` and
  `-f/-F/--input` handling.
- The MCP tool-name check blocks `create_pull_request_review` and similar review tools, which
  do not push code.
