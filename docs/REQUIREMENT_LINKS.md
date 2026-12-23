# Requirement links — IDs from commit messages and PR text (TRC-26)

`agent-tracer evidence link` finds requirement IDs (Jira keys, `REQ-…`, AUTOSAR `SWS_…`/`SWR_…`,
DOORS- or Polarion-style `SYS-SSR-42`, or your own regexes) in commit messages and pull request
text, and writes them into an [Evidence Pack](evidence-pack.md). Every commit that cites an ID is
linked to it, and every commit that cites none is flagged.

It fills the sections schema v0 already has; the pinned schema does not change:

| Pack field | What `link` writes |
|---|---|
| `change.commits[]` | Commits read from git (when the pack does not list them yet), each with `requirement_ids` |
| `change.pull_request.requirement_ids` | IDs in the PR title and body |
| `requirements[]` | One entry per ID, with `source` and `uri` when a pattern defines them |
| `trace_links[]` | `method: explicit`, `found_in: commit_message`, `pr_title` or `pr_body`, target `commit` (full SHA) or `pull_request` (number) |
| `checks[]` | One `REQUIREMENT-IDS` check: `pass`, `warn` (some commits untagged), `fail` (with `--strict`) or `not_run` (no commits) |

Design notes: [design/2026-12-21-requirement-links.md](design/2026-12-21-requirement-links.md).

## Quick start

```bash
# Look at a branch: which commits cite an ID, which do not (no pack needed)
agent-tracer evidence link --range origin/main..HEAD

# Fill a pack, with the PR text from GitHub
gh pr view 412 --json number,title,body,url,state,isDraft > pr.json
agent-tracer evidence link --pack pack.json --range origin/main..HEAD --pr-json pr.json -o linked.json
agent-tracer evidence validate linked.json

# CI gate: every commit must cite a BRK key
agent-tracer evidence link --range origin/main..HEAD --project BRK --strict
```

`python -m backend.evidence link ...` is the same command. Report output:

```
4 commit(s), 2 cite a requirement ID, 1 untagged
  5d1f0a9c2e  BRK-12                   BRK-12: clamp torque
  8b3e47d01a  (none)                   Fix whitespace   <- untagged
  c2a9f3e6b4  SWS_Com_00123, REQ-7, BRK-12 Add test
  e0d4c8b7a1  merge                    Merge branch 'main' into feature
PR #412: title (none); body BRK-12
REQUIREMENT-IDS: warn — 1 of 3 commit(s) cite no requirement ID
```

Exit codes: `0` the check passed, warned or did not run; `1` it failed (`--strict` with an
untagged commit) or the linked pack does not validate; `2` bad input (unreadable file, bad regex,
unknown format, failed `git log`).

## Options

| Option | Meaning |
|---|---|
| `--pack PACK` | Pack to fill. Without it, `link` only prints the report (`--format text` or `json`). |
| `-o FILE` | Where to write the linked pack (default stdout; the report then goes to stderr). |
| `--repo-dir DIR`, `--range RANGE` | Read commits with `git log RANGE` (oldest first). Without `--range`, the commits the pack already lists are used. |
| `--pr-json FILE` | PR as JSON: `gh pr view N --json number,title,body,url,state,isDraft`, or a schema-shaped `pull_request`. |
| `--pr-number N`, `--pr-title T`, `--pr-body-file F` | PR text without `gh` (`-` reads the body from stdin). |
| `--formats a,b` | Built-in formats to use (default `req,autosar,doors,jira`; `none` for custom patterns only). |
| `--pattern [NAME=]REGEX` | Extra pattern, repeatable. A named group `id` picks the ID out of the match. |
| `--project KEY` | Accept only built-in matches whose key (the part before the first `-` or `_`) is `KEY`; repeatable. |
| `--ignore-prefix KEY` | Keys never taken as requirements; replaces the default list. |
| `--include-merges` | Also flag merge commits that cite no ID (by default they are listed but not flagged). |
| `--strict` | Untagged commits make the check `fail` with `blocker` findings. |
| `--config FILE` | JSON with `formats`, `patterns`, `projects`, `ignore_prefixes`, `include_merges`, `strict`. Flags given on the command line win; `--pattern` adds to the file's patterns. |
| `--at TIME` | RFC 3339 time for the check, for reproducible packs. |

## Built-in formats

Matches are case-sensitive and never start or end inside a longer word (`abcBRK-12`,
`BRK-12abc` and `brk-12` are not IDs). When two matches overlap, the longer one wins, then the
earlier format in this list.

| Format | Shape | Examples |
|---|---|---|
| `req` | `REQ` + `-` or `_` + segments | `REQ-123`, `REQ_BRK_001`, `REQ-SYS-4.2` |
| `autosar` | `SWS`, `SRS`, `SWR`, `SYS`, `SSR`, `TSR`, `FSR`, `HSR`, `ECUC`, `PRS`, `RS` joined by `_`, ending in a number | `SWS_Com_00123`, `SRS_BSW_00005`, `SWR_BRK_12` |
| `doors` | Two or more upper-case segments joined by `-`, then a number | `SYS-SSR-42`, `BRK-SWR-7` |
| `jira` | Key of 2–10 characters (upper-case letter, then upper-case letters, digits or `_`), `-`, a number without a leading zero | `BRK-123`, `SWR-101`, `ELIB-7` (also Polarion, YouTrack, Linear keys) |

These are common shapes, not the exact rules of any tool: your DOORS module prefixes or Polarion
project IDs decide what an ID looks like. Restrict them with `--project`, or switch formats off
and give your own patterns.

**Not requirements.** Key-number shapes that are standards, encodings or algorithms are ignored
for the built-in formats: `AES ANSI ASIL CVE CWE ECMA GPT HTTP IEC IEEE ISO MD RFC RSA SAE SHA
SSL TLS UTF` (so `UTF-8`, `SHA-256`, `ISO-26262` and `CVE-2024-1234` are not linked). Custom
patterns are never filtered: a pattern you write is taken at its word.

**ID shape.** An ID must fit the schema's `requirement_id` (`[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}`).
A custom match that does not (it has a space, say) is not linked; it is listed under
"not linked" in the report and as an `info` finding.

## Custom patterns and team config

A team file keeps everyone on the same rules. [`examples/evidence/config/requirement-links.json`](../examples/evidence/config/requirement-links.json):

```json
{
  "formats": ["req", "autosar", "doors"],
  "projects": ["REQ", "SWS", "SRS", "SYS"],
  "patterns": [
    {"name": "jira-brk", "regex": "BRK-[1-9][0-9]*", "source": "Jira",
     "uri": "https://jira.example.com/browse/{id}"},
    {"name": "doors-next", "regex": "DNG-(?P<id>[0-9]{3,})", "source": "DOORS Next",
     "uri": "https://doors.example.com/rm/resources/{id}"}
  ]
}
```

`source` and `uri` (with `{id}`) fill `requirements[].source` and `.uri`. A pattern only gets
the IDs it finds first, so when a custom pattern should own a key that a built-in format also
matches (`BRK-12` above), leave that built-in format out. A regex that matches empty text is
refused.

## The `REQUIREMENT-IDS` check

| Status | When |
|---|---|
| `pass` | Every non-merge commit cites at least one ID (in its message, or already in the pack's `requirement_ids`). |
| `warn` | Some commits cite none: one `warning` finding per commit, with its short SHA, subject and the full SHA in `x-commit`. |
| `fail` | The same, with `--strict` (findings are `blocker`). |
| `not_run` | No commits, or only merge commits. |

`info` findings note a pull request that cites no ID and matches that were not valid IDs. A
commit is not excused because the PR cites an ID; the finding names the PR's IDs to help.

Running `link` again replaces the `REQUIREMENT-IDS` check and adds no duplicate links or
requirements. Anything else in the pack (other checks, requirements, trace links, commit
messages it already lists) is kept. A sealed pack (`integrity.content_sha256`) is resealed; a
signed pack is refused, because any edit voids its signatures, so link before signing.

## Python

```python
from backend.evidence.requirements import commits_from_git, find_ids, link_pack, make_config

config = make_config(projects=['BRK'], strict=True)
find_ids('BRK-12: clamp torque (SWS_Com_00123)', config)       # ['BRK-12', 'SWS_Com_00123']
linked, report = link_pack(pack, commits=commits_from_git('.', 'origin/main..HEAD'), config=config)
report['check']['status']                                       # 'pass', 'warn', 'fail' or 'not_run'
```

## Limitations

- Only explicit IDs are found. An ID in a branch name, a code comment, a test tag or the
  requirements tool itself is not read (`found_in: code_comment` and `test_tag` are left for
  later work), and nothing is inferred from file paths or diffs.
- An ID is linked because it is written down, not because it exists: `link` does not check the
  requirement against Jira, DOORS or Polarion, or its status, ASIL or baseline.
- A cited ID says the author claims a link; whether the change implements the requirement is
  for review and verification.
- Commit authors' names are copied from git into `change.commits[].author`, as the schema
  allows; drop them before sharing a pack if that matters.
