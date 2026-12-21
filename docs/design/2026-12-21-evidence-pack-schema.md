# Evidence Pack schema v0

## Problem

When a coding agent changes code, the evidence a reviewer needs is scattered: the diff and
commit messages in git, the conversation and tool calls in the agent's log, test results in CI,
approvals in the code host, requirement IDs in Jira. Agent Tracer's ISO 26262 rule pack (#10,
#11) already reads captured sessions and judges them, but its output is a report about one
session, not a portable record of one change. There is no single document a functional safety
engineer, an auditor or a reviewer on another team can open, check for tampering, and map to the
work products their process asks for.

## Backlog item and goal

- **TRC-24 (P0)**, roadmap "Jan: Evidence Pack v0": *Evidence Pack: schema v0 for an AI-assisted
  change (JSON Schema plus docs/evidence-pack.md).*
  - Verification: the schema validates sample packs; the schema version is pinned by hash.
  - Validation: a functional-safety engineer can map each field to an ISO 26262 part 8 work
    product.
- Product goal: agent-tracer as the best tracing and analysis tool for developers, on laptops or
  in the cloud. The pack turns a trace into something that leaves the laptop: attached to a PR,
  archived with a release, or handed to an assessor, without the reader installing anything.
- Later items write into this schema: TRC-25 (Claude Code recorder via hooks), TRC-26
  (requirement IDs from commits and PR text), TRC-27 (traceability, verification after last
  edit, test tampering checks), TRC-28 (signed, hash-chained export).

## Goals

- One JSON Schema (draft 2020-12) for one AI-assisted change, versioned `0.N`, with fields for
  the change, the agent and its configuration, the trajectory in order, verification, reviews,
  requirements and trace links, check results, safety context and integrity.
- Pin the schema by SHA-256, refuse a schema file that drifts from the pin, and let a pack name
  the schema hash it was validated against.
- Validate offline with no new dependency, deterministically, with error messages that name the
  JSON path.
- Room for TRC-25 to TRC-28 without breaking changes.
- A doc with a proposed field → ISO 26262-8 work-product mapping that does not claim compliance.

## Non-goals

- Producing packs from captured sessions (TRC-25, TRC-26), running the checks (TRC-27), and
  signing or chaining packs (TRC-28).
- A UI or API endpoint for packs.
- Certifying anything, or deciding which work products a project needs; that is the safety plan's
  job.
- Full JSON Schema support in the bundled validator.

## Design

The pack is a single JSON object. Required: `format` (constant), `schema_version`, `pack_id`,
`created_at`, `generator`, `change` (`repository`, `head_commit`) and `agent` (`name`).
Everything else is optional so a recorder can emit a minimal pack on day one and fill sections in.

Choices that keep later items additive:

- **One shared `seq`** across prompts, tool calls, edits and verification runs. "Tests after the
  last edit" (TRC-27) is a comparison of integers; an edit or a test run shares the `seq` of the
  tool call that produced it, which is how hook-based recording (TRC-25) sees them.
- **Separate lists per entry kind** (`prompts`, `tool_calls`, `edits`) rather than one
  polymorphic event list, so the schema needs no `oneOf`, each list has precise required fields,
  and error messages stay readable.
- **Closed objects with an `x-` escape hatch.** Every object sets `additionalProperties: false`
  (typos fail) and `patternProperties: {"^x-": true}` (producers can extend without a schema
  change).
- **Minor versions only add.** `0.N` packs stay valid under later `0.M` schemas; a reader that is
  older than the pack reports the newer version once instead of a wall of unknown-field errors.
- **Hashes instead of content** for prompts, diffs, tool input/output and reports, so a pack can be
  shared without leaking prompts; content is optional and marked `redacted` when withheld.
- **Reserved integrity fields.** `integrity.content_sha256` with a named canonicalization is
  checked now; `previous_pack_sha256` and `signatures[]` are defined for TRC-28.
- **Claims, not verdicts.** `safety_context.tool_confidence` and `checks[]` record what a tool
  asserted, with `assessed_by` to show who still has to confirm it.

The schema file is pinned twice: `SCHEMA_SHA256` in `backend/evidence/pack.py` (enforced by
`load_schema()`), and a literal in `tests/test_evidence_pack.py`. `RELEASED_SCHEMAS` maps every
released minor to its hash so `schema_sha256` in a pack can be checked. `.gitattributes` marks
the schema `-text` so checkouts on any platform keep the pinned bytes.

## Architecture

```mermaid
flowchart LR
    subgraph producers["Producers (later items)"]
        rec["TRC-25 Claude Code hooks"]
        req["TRC-26 requirement links"]
        chk["TRC-27 checks"]
        sig["TRC-28 signed export"]
    end
    rec --> pack[("Evidence pack JSON")]
    req --> pack
    chk --> pack
    sig --> pack
    pack --> parse["parse_pack<br/>strict JSON"]
    schema[["evidence-pack-v0.json<br/>pinned SHA-256"]] --> load["load_schema<br/>refuses drift"]
    parse --> v1["validator.py<br/>draft 2020-12 subset"]
    load --> v1
    v1 --> v2["consistency rules<br/>version, seq, times, files, digest"]
    v2 --> out["errors with JSON paths<br/>exit 0 / 1 / 2"]
```

Code:

- `backend/evidence/schemas/evidence-pack-v0.json` — the schema.
- `backend/evidence/validator.py` — keyword subset, `check_schema()` refuses anything else.
- `backend/evidence/pack.py` — pin, strict parse, consistency rules, canonical digest.
- `backend/evidence/__main__.py` — `validate`, `schema`, `digest`; also reachable as
  `agent-tracer evidence ...` through `backend/cli.py`.
- `examples/evidence/` — minimal, full, schema-invalid and tampered samples.

## Alternatives

- **Depend on `jsonschema`.** The reference implementation, but a new runtime dependency (plus
  `referencing`, `rpds-py`, `attrs`) for a laptop tool that so far needs only FastAPI, Uvicorn
  and Pydantic. The subset validator is about 200 lines, refuses unsupported keywords, and is
  cross-checked against `jsonschema` in tests whenever it is installed.
- **Pydantic models as the source of truth.** Already a dependency, but the deliverable is a
  language-neutral schema other tools (CI in other languages, assessors' tooling) can use; a
  generated schema would change with Pydantic versions and break the hash pin.
- **One polymorphic `events` list** mirroring the trace store. Closer to the raw trace, but
  needs `oneOf`/`if`-`then` to type each event, gives poor errors, and pushes trace internals
  into an interchange format.
- **in-toto / SLSA provenance attestation as the envelope.** A good fit for TRC-28's signed
  export (the pack can be the predicate), but it does not define the change, trajectory and
  traceability content this item is about.
- **Pin by canonical-JSON hash instead of bytes.** Robust to whitespace, but `sha256sum` on the
  file would not match the published pin; bytes plus `.gitattributes` keep the check trivial.

## Testing

`tests/test_evidence_pack.py` (90 tests, no FastAPI needed):

- Pin: file bytes match both pins and `RELEASED_SCHEMAS`; an edited schema is refused.
- Schema: declares draft 2020-12; uses only supported keywords; `check_schema` refuses `oneOf`,
  unknown formats and types, unresolvable or remote `$ref`.
- Samples: minimal and full are valid; the full sample exercises every top-level section; the
  invalid sample yields exactly seven listed errors; the tampered sample fails only on its digest
  and passes once the edit is undone.
- Digest: independent of key order, whitespace and the integrity member; Unicode not escaped;
  `with_digest` does not mutate input; NaN cannot be sealed.
- Forward compatibility: `x-` keys on every object; unknown keys rejected; a newer minor is
  reported once; `schema_sha256` must be the released hash.
- Consistency: duplicate `seq`, prompts sharing a `seq`, edits sharing a tool call's `seq`,
  end-before-start across UTC offsets and nanosecond fractions, renamed files, duplicate paths.
- Shapes: full lowercase commit IDs (SHA-1 and SHA-256), `pack_id`, coverage ratios, unique
  requirement IDs, nullable `previous_pack_sha256`.
- Parsing: duplicate keys, NaN, Infinity, non-object, truncated JSON, unreadable files.
- Validator subset: booleans are not integers, `1.0` is an integer and equals `1`, infinity is
  not a number, type arrays, boolean subschemas, RFC 3339 edge cases (leap day, leap second,
  hour 24, offset +24:00).
- Cross-check with `jsonschema` (skipped when it is not installed, as in CI).
- CLI: exit codes 0/1/2, JSON output, `schema`, `schema --print`, `digest -o`, a drifted schema,
  and `agent-tracer evidence` dispatch and help.
- Docs: every top-level field appears in the work-product mapping table, and the doc carries the
  pinned hash.

## Risks and follow-ups

- **Mapping accuracy.** The ISO 26262-8 mapping is a proposal written without a functional safety
  engineer's review; clause names follow the 2018 edition. Follow-up: have the owner's FuSa
  contact review it before anyone cites it.
- **Canonicalization across languages.** v0 matches Python's `json.dumps`; non-integral floats
  may format differently elsewhere. TRC-28 may switch to RFC 8785 (JCS) as a new
  `canonicalization` value.
- **Digest is not a signature.** Anyone who edits a pack can recompute the digest. TRC-28 adds
  signatures and chaining.
- **Pin churn.** Every schema edit moves two pins; that friction is intended.
- **Subset validator drift.** Mitigated by `check_schema()` refusing unknown keywords and by the
  `jsonschema` cross-check; adding `jsonschema` to the test extras would make that check run in CI
  (an owner decision, since it adds a test dependency).
- Follow-ups: a producer that writes a pack from an Agent Tracer session plus the rule-pack report
  (feeds TRC-25/27), and an API endpoint once a producer exists.
