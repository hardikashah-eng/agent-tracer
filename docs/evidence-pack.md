# Evidence Pack — schema v0

An **evidence pack** is one JSON document per AI-assisted code change. It records what changed,
which agent made the change and how it was configured, what the agent did on the way (prompts,
tool calls, edits in order), how the result was verified and reviewed, which requirements it
traces to, which automated checks ran, and a digest that shows whether the pack was altered
after it was written.

It is meant to travel with the change: attach it to a pull request, keep it next to a release,
or hand it to a functional safety assessor. A reviewer should be able to answer "who changed
this, under which requirement, and was it tested after the last edit?" from the pack alone.

**The pack does not certify anything.** It is evidence for your safety case and for your
assessor. A valid pack says the record is well formed, not that the change is safe or that a
process complies with ISO 26262.

- Schema: [`backend/evidence/schemas/evidence-pack-v0.json`](../backend/evidence/schemas/evidence-pack-v0.json)
  (JSON Schema draft 2020-12)
- Pinned SHA-256 of schema 0.1:
  `f00331d7109956789a37ef15a982ac54588619acc63f61f79fd150bc86f6c4ac`
- Samples: [`examples/evidence/`](../examples/evidence/) — `minimal.json` and `full.json` are
  valid; `invalid-schema.json` breaks the schema; `invalid-tampered.json` was edited after it
  was sealed.
- Design notes: [design/2026-12-21-evidence-pack-schema.md](design/2026-12-21-evidence-pack-schema.md)

## Quick start

```bash
agent-tracer evidence validate examples/evidence/full.json        # or: python -m backend.evidence validate ...
agent-tracer evidence validate examples/evidence/*.json --format json
agent-tracer evidence schema                                      # version, path and pinned SHA-256
agent-tracer evidence schema --print                              # the schema itself
agent-tracer evidence digest pack.json -o sealed.json             # fill integrity.content_sha256
```

Exit codes: `0` every pack is valid, `1` at least one pack is invalid, `2` a file could not be
read or the installed schema does not match its pin.

```python
from backend.evidence import load_pack, validate_pack, with_digest

errors = validate_pack(load_pack('pack.json'))   # [] when valid, else "<json path>: <problem>" strings
sealed = with_digest(pack_dict)                   # copy with integrity.content_sha256 filled in
```

Validation needs no network and no extra package: Agent Tracer ships a small validator for the
JSON Schema keywords the schema uses (see [Validator](#validator)). Any draft 2020-12 validator
accepts the same packs.

## What validation checks

1. **Schema.** Types, required fields, enums, ID and hash shapes, RFC 3339 timestamps, and no
   unknown keys. Keys that start with `x-` are allowed on every object for producer extensions.
2. **Consistency rules** a schema cannot state:
   - `schema_version` is `0.N` with N no higher than this release reads (today `0.1`); a newer
     minor is reported once, without listing its new fields as errors.
   - `schema_sha256`, when present, is the released hash of that `schema_version`.
   - `seq` values are unique within `trajectory.prompts`, `trajectory.tool_calls`,
     `trajectory.edits` and `verification`. An edit or a verification run may share the `seq`
     of the tool call that made it; a prompt may not share a `seq` with anything.
   - `ended_at` is not before `started_at` (sessions) and `finished_at` is not before
     `started_at` (verification), comparing instants across UTC offsets.
   - A file with `change_type: renamed` names its `previous_path`; a path is listed once.
   - `integrity.content_sha256`, when present, matches the pack's content.

The JSON is parsed strictly: duplicate keys, `NaN`, `Infinity` and numbers too large for a
64-bit float (such as `1e999`, which would read as Infinity) are refused, because they make a
record ambiguous and cannot be canonicalized for `integrity.content_sha256`.

## Structure

Required: `format`, `schema_version`, `pack_id`, `created_at`, `generator`, `change`, `agent`.
Everything else is optional, so a recorder can start with the [minimal sample](../examples/evidence/minimal.json)
and fill sections in as it learns more.

| Field | Contents |
|---|---|
| `format` | Always `agent-tracer/evidence-pack`. |
| `schema_version` | `0.N`. |
| `schema_sha256` | Optional: SHA-256 of the schema file the producer validated against. |
| `pack_id`, `created_at` | Producer-assigned ID; RFC 3339 time with `Z` or an offset. |
| `generator` | `name`, `version` of the tool that wrote the pack. |
| `change` | `repository`, `head_commit` (full 40- or 64-hex ID), optional `base_commit`, `branch`, `title`, `description`, `commits[]` (`sha`, `message`, `author`, `authored_at`, `requirement_ids`), `pull_request` (`number`, `url`, `title`, `body`, `state`, `requirement_ids`), `files[]` (`path`, `change_type`, `previous_path`, line counts, `sha256_after`, `is_test`, `safety_relevant`, `asil`, `component`). |
| `agent` | `name`, optional `version`, `model`, `provider`, `harness`, `initiator`, `configuration_sha256` (hash of settings, rules and tool allowlist as run). |
| `sessions[]` | `session_id`, `source` (`agent-tracer`, `claude-code-hooks`, `claude-code-log`, `codex-log`, `otlp`, `manual`, `other`), times, `trace_sha256`, `uri`. |
| `trajectory` | `recorder` (`name`, `version`, `mode`), `complete`, `prompts[]` (`seq`, `role`, `sha256`, optional `text`, `redacted`), `tool_calls[]` (`seq`, `tool`, `call_id`, `status`, input/output hashes, `summary`), `edits[]` (`seq`, `path`, `operation`, `tool`, `call_id`, `diff_sha256`, line counts, `is_test`, `requirement_ids`). |
| `verification[]` | `type` (`unit_test`, `integration_test`, `system_test`, `hil_test`, `static_analysis`, `coverage`, `build`, `lint`, `other`), `passed`, `source` (`recorded`, `ci`, `inferred`, `manual`), optional `seq`, `tool`, `tool_version`, `qualified`, `command`, `commit`, times, `counts`, `coverage` (0–1 ratios), `tests`, report hash and URI. |
| `reviews[]` | `reviewer`, `decision`, optional `role`, `independent`, `at`, `commit`, `uri`. |
| `requirements[]` | `id`, optional `title`, `status`, `asil`, `source`, `uri`, `baseline_sha256`. |
| `trace_links[]` | `requirement_id` → `target` (`kind`: commit, pull_request, file, edit, verification, test; `ref`), `found_in`, `method` (`explicit` or `inferred`). |
| `checks[]` | `id` (e.g. `TRACE`), `status` (`pass`, `fail`, `warn`, `pending`, `not_run`, `error`), `engine`, optional `name`, `engine_version`, `summary`, `at`, `findings[]` (`severity`, `message`, `evidence_seqs`, `paths`, `requirement_ids`). |
| `safety_context` | `asil`, `components`, manifest and requirements-baseline hashes, `tool_confidence` (`TI1`/`TI2`, `TD1`–`TD3`, `TCL1`–`TCL3`, `basis`, `assessed_by`). These are claims for an assessor to confirm. |
| `limitations[]` | Plain sentences on what the pack does not show. |
| `integrity` | `canonicalization`, `content_sha256`, optional `previous_pack_sha256` (null for the first pack in a chain) and `signatures[]` (`key_id`, `algorithm`, `value`, `signed_at`). |

**Requirement links.** `agent-tracer evidence link` fills `change.commits[].requirement_ids`,
`change.pull_request.requirement_ids`, `requirements[]`, `trace_links[]` and a `REQUIREMENT-IDS`
check from commit messages and PR text, and flags commits that cite no ID; see
[REQUIREMENT_LINKS.md](REQUIREMENT_LINKS.md).

**Ordering.** Every trajectory entry carries a `seq` from one shared sequence, so "which edit was
last" and "did the tests run after it" are plain comparisons: the last edit is the highest
`trajectory.edits[].seq`; a run verifies it when its `seq` is higher, or when its `commit` equals
`change.head_commit`.

**Prompts without content.** A prompt is identified by the SHA-256 of its text. Include `text`
only when the prompt may leave your machine; mark `redacted: true` when it was withheld.

## Field to work-product mapping

**This mapping is a proposal for discussion with your functional safety manager and assessor.**
It shows which ISO 26262-8:2018 clause and work product each field can contribute evidence to.
Your safety plan decides which work products apply and what they must contain. Clause names
follow the second edition (2018); check the numbering against your licensed copy. Using this
schema does not certify a tool, a process or a change, and it does not by itself satisfy any
clause.

| Field | ISO 26262-8:2018 clause | Work product it contributes to (proposed) | What the field supplies | Not covered by the field |
|---|---|---|---|---|
| `format` | 10 Documentation management | Documentation identification | Identifies the document type | — |
| `schema_version` | 10 Documentation management | Documentation identification and versioning | Version of the record's structure | — |
| `schema_sha256` | 10 Documentation management; 7 Configuration management | Documentation identification; configuration item identification | Exact schema the record was checked against | — |
| `pack_id` | 10 Documentation management | Unique document identification | Stable ID to cite the record | Storage and retention rules |
| `created_at` | 10 Documentation management | Documentation identification (date) | When the record was written | — |
| `generator` | 11 Confidence in the use of software tools | Input to the tool criteria evaluation (tool and version used) | Which tool produced the record | Classification of the generator itself |
| `change` | 8 Change management; 7 Configuration management | Change request and change report; configuration item identification (baseline and resulting commits, changed files) | What changed, from which baseline, in which PR | Impact analysis and change approval decision |
| `agent` | 11 Confidence in the use of software tools | Input to the criteria evaluation report (tool identity, version, configuration, use case) | Which AI tool and configuration produced the change | The TI/TD rating and its justification |
| `sessions` | 8 Change management; 10 Documentation management | Change report (record of how the change was carried out) | Links to the full trace and its digest | — |
| `trajectory` | 11 Confidence in the use of software tools; 8 Change management | Evidence for tool error detection (TD) argument; change report detail | Prompts, tool calls and edit order | Whether the recorder saw everything (see `complete`) |
| `verification` | 9 Verification | Verification report (results, tools, coverage, commit verified) | What ran, on which commit, with which result | Verification plan and specification |
| `reviews` | 9 Verification; 8 Change management | Verification report (review results); change approval record | Who reviewed, independence, decision | Required independence level (from your safety plan, ISO 26262-2) |
| `requirements` | 6 Specification and management of safety requirements | Safety requirements traceability (requirement identity, status, ASIL, baseline) | Requirements the change claims to implement | The requirement specification itself |
| `trace_links` | 6 Specification and management of safety requirements | Traceability between requirements, implementation and verification | Where each requirement ID was cited | Completeness of traceability (a later check) |
| `checks` | 9 Verification; 11 Confidence in the use of software tools | Verification report; evidence for the TD argument | Automated check results with evidence pointers | Qualification of the checking tool |
| `safety_context` | 11 Confidence in the use of software tools; 6 Specification and management of safety requirements | Criteria evaluation report inputs (TI, TD, TCL); ASIL allocation used for the check | Classification the change was checked under | Assessor sign-off (`assessed_by` is a name, not a signature) |
| `limitations` | 10 Documentation management | Documentation content (scope and known gaps) | What the record does not show | — |
| `integrity` | 7 Configuration management; 10 Documentation management | Configuration item integrity; protection of documentation against unintended change | Digest to detect edits; room for a hash chain and signatures | Who holds signing keys (follow-up) |

Related clauses outside part 8 that reviewers often ask about: ISO 26262-6 clause 9 (software
unit verification) for the `verification` entries, and ISO 26262-2 (safety management,
confirmation measures) for review independence.

## Versioning and the schema pin

- Major version 0 lives in one file, `evidence-pack-v0.json`. A breaking change gets a new file
  (`evidence-pack-v1.json`) with `schema_version` `1.N`; the `format` value stays the same.
- Minor versions (`0.1`, `0.2`, …) only **add** optional properties or enum values. A pack
  written for `0.N` stays valid under every later `0.M`. A reader older than the pack reports
  the newer version once instead of rejecting each new field.
- The schema file is pinned by the SHA-256 of its bytes in `backend/evidence/pack.py`
  (`SCHEMA_SHA256`, `RELEASED_SCHEMAS`) and again in `tests/test_evidence_pack.py`.
  `load_schema()` refuses a file that does not match, and `.gitattributes` keeps git from
  changing its line endings. Changing the schema means moving both pins in the same commit and
  adding the new hash to `RELEASED_SCHEMAS`.
- Check the pin yourself: `sha256sum backend/evidence/schemas/evidence-pack-v0.json`.

## Integrity and canonicalization

`integrity.content_sha256` is the SHA-256 of the pack **without** its `integrity` member, written
as JSON with sorted keys, separators `,` and `:`, no ASCII escaping, UTF-8
(`canonicalization: agent-tracer-c14n-v0`). Key order and whitespace do not change the digest;
any change to a value does. `agent-tracer evidence digest pack.json -o sealed.json` fills it in.

v0 canonicalization matches Python's `json.dumps(..., sort_keys=True, separators=(',', ':'),
ensure_ascii=False)`. For strings, integers and booleans it agrees with RFC 8785 (JCS); float
formatting can differ between languages, so producers in other languages should avoid
non-integral floats outside `coverage` ratios or recompute the digest with Agent Tracer. A
digest is not a signature: anyone who edits the pack can recompute it. Signatures and hash
chains are reserved fields (`signatures`, `previous_pack_sha256`) for the signed export.

## How the next items fill the pack

The schema already holds the fields the next roadmap items write, so they add data, not
breaking changes:

| Item | Writes |
|---|---|
| TRC-25 Claude Code recorder (hooks) | `sessions[]` with `source: claude-code-hooks`, `trajectory` (prompts by hash, tool calls, edits in order), `verification[]` with `source: recorded` and `seq` after the edits |
| TRC-26 Requirement IDs from commits and PR text | `change.commits[].requirement_ids`, `change.pull_request.requirement_ids`, `requirements[]`, `trace_links[]` with `found_in: commit_message`, `pr_title` or `pr_body` |
| TRC-27 Checks: traceability, verification after last edit, test tampering | `checks[]` with findings that point at `evidence_seqs` |
| TRC-28 Signed, hash-chained export | `integrity.previous_pack_sha256`, `integrity.signatures[]`, possibly a new `canonicalization` value |

## Validator

`backend/evidence/validator.py` implements the JSON Schema keywords the schema uses: `type`,
`properties`, `required`, `additionalProperties`, `patternProperties`, `items`, `minItems`,
`maxItems`, `uniqueItems`, `enum`, `const`, `pattern`, `minLength`, `maxLength`, `minimum`,
`maximum`, `format: date-time`, local `$ref` and `$defs`. `check_schema()` refuses any other
keyword, so the schema cannot gain a constraint the validator would silently skip. It differs
from a full implementation in two deliberate ways: `format: date-time` is asserted (not just an
annotation), and only local `$ref` is resolved. When the `jsonschema` package happens to be
installed, the test suite cross-checks that both validators agree on the samples.

## Limitations

- A pack records what its producer captured. Uninstrumented edits, or tests run outside the
  recorded session and not reported by CI, are invisible.
- `safety_context.tool_confidence` and `checks` are claims by the producing tool. An assessor
  decides whether they hold.
- Hashes of prompts, diffs and reports prove sameness only if the referenced content is kept
  somewhere the reviewer can reach.
- The ISO 26262 mapping above is a proposal; it does not make a tool qualified or a process
  compliant.
