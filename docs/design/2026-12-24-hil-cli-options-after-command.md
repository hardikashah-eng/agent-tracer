# hil CLI: `--json` and `--cwd` after the command

**Problem.** `python -m backend.hil` declared `--json` and `--cwd` on the top-level parser
only. The docs say "add `--json` for machine-readable output", and agents and scripts
usually add it at the end: `hil run --json`, `hil status --json`. argparse rejected that with
"unrecognized arguments: --json" and exit 2, which the HIL exit-code table defines as
"configuration or input error". `hil run --json` therefore submitted nothing, and a caller
parsing stdout as JSON got an empty stdout and a usage message on stderr. `--cwd` had the
same problem.

**Change.** Each subcommand also accepts `--json` and `--cwd`, with
`default=argparse.SUPPRESS`. A subcommand that doesn't see the option leaves the top-level
value alone, so `hil --json run` behaves as before. When `--cwd` is given in both places, the
one after the command wins (argparse copies the subcommand's values last).

**Not changed.** Exit codes, output format and the MCP server. Other CLIs in the repo
(`backend.perf`, `backend.advisor`, …) aren't touched here.

**Trade-offs.** The options appear twice in `--help` (top level and per command). That is the
usual argparse cost of accepting a global option in both positions; a custom parser would hide
it but adds code for little gain.
