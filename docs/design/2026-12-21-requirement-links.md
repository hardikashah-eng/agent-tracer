# Design: requirement IDs from commit messages and PR text (TRC-26)

## Problem

The Evidence Pack (schema v0) has places for requirement traceability — `change.commits[].requirement_ids`,
`change.pull_request.requirement_ids`, `requirements[]` and `trace_links[]` — but nothing fills
them. A reviewer or functional safety assessor asking "which requirement does this change
implement, and which commits cite none?" has to read every commit message by hand. Teams write
IDs in many shapes (Jira keys, `REQ-…`, AUTOSAR `SWS_…`, DOORS or Polarion IDs), so a single
hard-coded regex either misses IDs or links `UTF-8` as a requirement.

## Backlog item and goal

- **TRC-26 (P0, ~2 days):** "Evidence Pack: requirement IDs linked from commit messages and PR text".
- **Verification:** parser tests on common requirement ID formats (Jira `KEY-123`, DOORS/Polarion-style
  IDs, `REQ-…`, `SWR_…`, configurable regexes).
- **Validation:** on a sample repo, every commit with an ID links to it and untagged commits are
  flagged.
- **Repo goal:** the best tracing and analysis tool for developers, on laptops or in the cloud. This
  item makes a pack answer the traceability question offline, from git alone, in CI or on a laptop.

## Goals

- Find requirement IDs in commit messages, PR titles and PR bodies with built-in formats plus
  configurable regexes (CLI flags or a team JSON file).
- Fill the existing schema v0 fields without changing the pinned schema.
- Flag every commit that cites no ID in one `REQUIREMENT-IDS` check, as `warn` by default and
  `fail` under `--strict`, so it can gate CI.
- Work without a pack (report mode) and with one (fill mode); be idempotent; keep everything
  already in the pack.
- No network, no new dependency.

## Non-goals

- Looking IDs up in Jira, DOORS or Polarion (existence, status, ASIL, baseline). That needs
  credentials and a connector per tool; a later item can fill `requirements[].status` and
  `baseline_sha256`.
- IDs in code comments, test tags or branch names (`found_in: code_comment`, `test_tag`).
- Inferring links from file paths or diffs (`method: inferred`).
- The traceability check over safety-relevant edits (TRC-27 owns the `TRACE` check).

## Design

One new module, `backend/evidence/requirements.py`, with four layers:

1. **Patterns.** `IdPattern(name, regex, builtin, source, uri_template)`. Built-in formats
   (`req`, `autosar`, `doors`, `jira`) are anchored so an ID never starts or ends inside a word.
   Custom patterns are `REGEX`, `NAME=REGEX` or `{"name", "regex", "source", "uri"}`; a named
   group `id` selects the ID. Patterns that fail to compile, match empty text, or have a `uri`
   without `{id}` are refused with a clear message.
2. **Scanner.** `scan_text` collects every match of every pattern, sorts by start, then longest,
   then format priority, and keeps non-overlapping matches (so `BRK-SWR-7` is one ID, not
   `SWR-7` too). Built-in matches whose key is on the ignore list (`UTF`, `SHA`, `ISO`, `CVE`, …)
   or not in `--project` are dropped; a dropped built-in match still blocks other built-in matches
   inside it, so no partial ID leaks out, but it does not block a custom pattern. A match outside
   the schema's `requirement_id` shape is reported as refused, never linked.
3. **Inputs.** `commits_from_git(repo, range)` runs `git log --reverse` with a unit-separated
   format (SHA, parents, author, author date, body); a range that starts with `-` is refused so it
   cannot become a git option. `pull_request_from_json` reads `gh pr view --json` output and maps
   `OPEN`+`isDraft` to `draft`.
4. **Linking.** `link_pack(pack, commits, pull_request, config, at)` deep-copies the pack, adds
   commits it does not list yet (by SHA; existing entries win), merges PR fields (only for the same
   PR number), unions IDs into `requirement_ids`, appends new `requirements[]` entries and
   de-duplicated `trace_links[]` (`method: explicit`), and replaces any earlier `REQUIREMENT-IDS`
   check. Merge commits are recognised by their parents (or, for commits the pack already lists,
   by a `Merge …` subject) and are not flagged unless `include_merges`. A sealed pack is resealed;
   a signed pack is refused.

The CLI is `agent-tracer evidence link`; its parser and handler live in the new module and
`backend/evidence/__main__.py` only registers them (three small edits).

## Architecture

```mermaid
flowchart LR
    subgraph Inputs
        G[git log RANGE] --> C[commits_from_git]
        P[gh pr view --json / --pr-title / --pr-body-file] --> R[pull_request_from_json]
        K[--pattern / --project / --config JSON] --> CFG[make_config / load_config]
        PK[pack.json] --> LP
    end
    C --> LP[link_pack]
    R --> LP
    CFG --> S[scan_text]
    LP --> S
    S --> LP
    LP --> OUT[linked pack: commits.requirement_ids, pull_request.requirement_ids, requirements, trace_links, REQUIREMENT-IDS check]
    OUT --> V[validate_pack against pinned schema v0]
    LP --> REP[report: text or JSON, exit code]
```

```mermaid
sequenceDiagram
    participant CI as CI job / developer
    participant CLI as evidence link
    participant Git as git
    participant Pack as Evidence Pack
    CI->>CLI: --pack pack.json --range origin/main..HEAD --pr-json pr.json --strict
    CLI->>Git: git log --reverse RANGE
    Git-->>CLI: commits (sha, parents, message)
    CLI->>CLI: scan messages, PR title, PR body
    CLI->>Pack: fill requirement fields, replace REQUIREMENT-IDS check, reseal if sealed
    CLI->>CLI: validate against schema v0
    CLI-->>CI: linked pack + report; exit 1 if an untagged commit (strict) or invalid pack
```

## Alternatives considered

- **One configurable regex, no built-ins.** Simplest, but every team would start from an empty
  config and most would write a Jira regex that links `UTF-8`. Built-ins with an ignore list give a
  useful default; `--formats none` keeps the pure-custom option.
- **Git trailers only (`Requirement: BRK-12`).** Precise and easy to parse, but most existing
  history writes IDs in the subject (`BRK-12: …`). Trailers are still found, because the whole
  message is scanned.
- **Treat a commit as tagged when its PR cites an ID.** Hides exactly the commits a reviewer wants
  to see (squash-merge aside). The finding names the PR's IDs instead, so the reviewer can decide.
- **Store parents or format names in the pack.** The schema has no field for them; `x-` keys
  would work but add noise to every commit. Parents are used only during linking; the finding
  carries the full SHA in `x-commit`, which the schema allows on findings.
- **A new schema minor (0.2) with a `requirement_link_config` section.** Not needed for this item
  and would move the pin; the check's `engine` and `engine_version` identify the rules used.

## Testing

`tests/test_evidence_requirements.py` (82 tests, all offline):

- Parser: each built-in format, ordering and de-duplication, word boundaries, punctuation and
  URLs, standards that are not requirements, case-insensitive ignore list, project keys, overlap
  resolution (`BRK-SWR-7`, `CVE-2024-1234`), format selection, empty input.
- Custom patterns: named `id` group, `NAME=REGEX`, objects with `source`/`uri`, refusal of bad,
  empty-matching and malformed patterns, matches outside the ID shape reported not linked.
- Config files: loading, overrides, extra patterns, every kind of bad file; the example config.
- Linking: all fields filled and the pack validates against the pinned schema; pass, warn, strict
  fail, merge handling, `not_run`; PR without IDs; existing content kept; idempotence; commits
  not duplicated; PR merge rules; reseal of a sealed pack; refusal of a signed one; long subjects.
- Sample repo (needs `git`): a temporary repository with a tagged, an untagged, a multi-ID commit
  and a merge; every tagged commit gets a trace link, the untagged one is the only finding.
- CLI: report mode (text, JSON, strict exit 1), fill mode through `agent-tracer evidence link`
  with `--pr-json`, commits from the pack, config file plus `--pattern`, exit 2 on bad input.

## Risks

- **False positives** from the `jira` and `doors` shapes (for example `PR-12` in prose).
  Mitigated by the ignore list, `--project`, and turning formats off; a false link is visible in the
  report and in `trace_links`.
- **False negatives** for formats we did not anticipate. Custom patterns cover them; the doc says
  plainly that the built-ins are common shapes, not any tool's exact rules.
- **Merge conflict with open PR #35** (Claude Code recorder): both add an entry to the dispatch
  dictionary in `main()` of `backend/evidence/__main__.py`. Everything else merges cleanly; the
  resolution is to keep both dictionaries' entries.
- **Author names** in `change.commits[].author` are personal data copied from git; the doc notes it.

## Follow-ups

- Read IDs from code comments and test tags (`found_in: code_comment`, `test_tag`) and from edit
  payloads recorded by TRC-25.
- Optional resolver that checks IDs against a requirements export (CSV/ReqIF) offline, filling
  `title`, `status`, `asil` and `baseline_sha256` and flagging unknown IDs.
- Feed `REQUIREMENT-IDS` into TRC-27's `TRACE` check (safety-relevant edits must cite an approved
  requirement).
- A GitHub Action recipe that runs `link --strict` on pull requests and attaches the pack.
