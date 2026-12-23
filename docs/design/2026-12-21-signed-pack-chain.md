# Signed, hash-chained evidence packs (TRC-28, JSON part)

## Problem

Schema v0 (#34) gives each evidence pack a content digest, `integrity.content_sha256`. A digest
shows that a pack changed, but anyone who edits a pack can recompute it, so it proves nothing to a
reviewer who did not produce the pack. A pull request also produces several packs, one per push,
and nothing ties them together: a pack can be dropped, replaced or copied in from another pull
request without a trace. The schema reserved `integrity.signatures[]` and
`integrity.previous_pack_sha256` for this; nothing writes or checks them yet.

## Backlog item and goal

- **TRC-28 (P0)**, roadmap "Feb: Evidence Pack MVP": *Evidence Pack: exporter for a signed,
  hash-chained JSON and PDF pack per pull request.*
  - Verification: signature and chain verify; a tampered pack fails.
  - Validation: a reviewer re-checks one claim from the raw logs inside the pack alone.
- The sheet lists it as depending on TRC-27 (the three checks, open in #43). The signing and
  chaining part does not: it reads only schema v0 fields already on main (`integrity`,
  `change.repository`, `change.pull_request.number`, `change.head_commit`, `created_at`), and
  signs whatever the pack holds, checks included once #43 lands. This change builds that part.
- Product goal: agent-tracer as the best tracing and analysis tool for developers, on laptops or
  in the cloud. A signed chain is what lets a pack leave the laptop or the CI runner and still be
  believed by someone else.

## Goals

- Sign a pack with Ed25519 and verify it with no new dependency.
- Link the packs of one pull request into a chain and verify the whole chain in one command,
  whatever order the files come in.
- Detect: edited content, edited chain link, forged signing time or key label, a dropped,
  replaced, duplicated or forked pack, a pack from another pull request, packs out of time order,
  and a last pack that is not for the expected head commit.
- Keep packs valid under the pinned schema v0: no schema change.
- Avoid the code that open PRs change (`backend/evidence/__main__.py`, `docs/evidence-pack.md`).

## Non-goals

- The PDF pack and a bundle that carries raw logs (needs a PDF library and a bundle format;
  follow-up).
- Wiring `seal` and `verify-chain` into `agent-tracer evidence` (one line, after #35, #36 and #43
  merge; see follow-ups).
- Keyless signing (Sigstore, GitHub OIDC), hardware keys, key revocation lists.
- The merge-blocking GitHub Action (TRC-29).

## Design

```mermaid
flowchart LR
    P1["pack (push 1)"] -->|"seal --first --key"| S1["sealed + signed<br/>previous: null"]
    P2["pack (push 2)"] -->|"seal --previous S1 --key"| S2["sealed + signed<br/>previous: sha(S1)"]
    S1 & S2 -->|"verify-chain --public-key"| R["report: per-pack errors,<br/>chain errors, ok"]
```

- **`backend/evidence/ed25519.py`.** RFC 8032 Ed25519 in pure Python (extended coordinates,
  strict decoding: canonical point encodings only, `S < L`). Verification always uses it.
  Signing uses `cryptography` when importable (constant time) and otherwise the pure-Python code;
  both produce identical bytes, and the tests check RFC 8032 vectors on both paths.
- **Signature payload, `agent-tracer-sig-v0`.** A domain line, then the canonical JSON of
  `format`, `scheme`, `canonicalization`, `content_sha256`, `previous_pack_sha256`, and the
  signature's own `algorithm`, `key_id` and `signed_at`. The content digest excludes `integrity`,
  so the chain link has to be signed explicitly; signing the signature's metadata stops a
  re-labelled key or a moved signing time.
- **Keys.** RFC 8037 JWK files. `key_id` = `ed25519:` + 32 hex digits of SHA-256(public key) and
  is checked against the key on load. `keygen` writes the private key with `O_EXCL` and mode
  0600 and never overwrites. Trust is only the public keys passed to the verifier.
- **`seal()`.** Recomputes the digest, sets the link (from a previous sealed pack, a digest,
  `None`, or keeps the current one), keeps existing signatures only when digest and link are
  unchanged (co-signing), adds one signature per key (replacing that key's old one), and refuses
  to return a pack that fails `validate_pack`. A previous pack must itself be sealed, valid, for the
  same repository and pull request, and not newer.
- **`verify_chain()`.** Validates each pack, checks its signatures (`valid`, `invalid`,
  `untrusted`, `unsupported`), then orders the packs by their links and reports forks, gaps,
  loops, duplicates, a first pack that does not start the chain, mixed pull requests, time order
  and the expected head commit. Packs are reported in chain order.
- **CLI.** `python -m backend.evidence.seal {keygen,seal,verify-chain}`; `add_seal_parsers()` and
  `run_seal()` are ready for `agent-tracer evidence`.
- **Samples.** `examples/evidence/chain/` holds two signed packs for one pull request and the
  sample signer's public key. They regenerate byte for byte from a published test seed.

## Alternatives considered

- **HMAC-SHA256 with the standard library.** No dependency, but a verifier needs the secret, so
  anyone who can check a pack can forge one. Not a signature.
- **Require `cryptography`.** Constant-time signing and less code, but a new runtime dependency
  for every install, including people who only read packs. Kept as an optional accelerator.
- **OpenSSH signatures (`ssh-keygen -Y sign`).** Reuses developers' SSH keys, but needs the
  OpenSSH binary at run time, which CI containers and Windows often lack, and a subprocess per
  signature. A possible later signer, since the `algorithm` field leaves room.
- **in-toto / DSSE envelope.** The right wrapper for supply-chain tooling (the schema design notes
  say so too), but it moves the signature outside the pack and changes the file a reviewer opens.
  A DSSE export of the same payload can come later.
- **Order packs as given on the command line.** Simpler, but CI and reviewers usually pass a
  glob; ordering by links is what proves the chain anyway.
- **Change the schema** (a `chain` object, a signed-fields list). Not needed: v0 reserved both
  fields, and a schema change would move the pin under three open PRs.

## Testing

- `tests/test_evidence_seal.py` (29 tests): RFC 8032 vectors on both signers; strict verification
  (flipped bit, non-canonical `S`, `y >= p`, wrong lengths); fallback without `cryptography`;
  key files (fingerprint, 0600, no overwrite, mismatched `x`, wrong `kid`, wrong key type);
  sealing (digest, link, determinism, co-signing, dropped stale signatures, refused previous
  packs, refused invalid packs); signature binding of link, time and key ID; chain checks (any
  order, tampering, untrusted signer, unsupported algorithm, fork, gap, duplicate, partial chain,
  mixed pull requests, time order, head commit, unsealed pack); committed samples regenerate and
  verify; CLI round trip, JSON output, exit codes and warnings.
- Full suite before and after, and `ruff check`, in the PR body.

## Risks

- **Pure-Python signing is not constant time.** Mitigated by preferring `cryptography` and by
  printing which signer ran; documented in docs/EVIDENCE_SIGNING.md.
- **Hand-written crypto.** Kept small, checked against RFC 8032 vectors, and cross-checked
  against `cryptography` whenever it is installed. Verification is strict, so a signature the
  pure code accepts is one OpenSSL would accept too.
- **A chain shows order, not completeness.** A producer that never sealed a pack for some push
  leaves no gap. `--expect-head-commit` closes the gap at the end; TRC-29 can require a pack for
  every push.
- **Float formatting.** Canonical JSON follows v0's rule; producers in other languages must
  follow the note in docs/evidence-pack.md before signing.

## Trade-offs and assumptions

- Ed25519 only, one algorithm string `ed25519`; other algorithms are reported as `unsupported`,
  never trusted.
- `key_id` is derived from the key, not chosen by the user, so it cannot be mislabelled; the cost
  is a less readable ID.
- Signatures are required by default in `verify-chain`; `--no-signatures` is an explicit opt-out.
  `seal` refuses to run with neither `--key` nor `--unsigned`.
- A chain covers one repository and one pull request number. Packs with no pull request can still
  chain, all with no pull request.
- `created_at` must not go backwards along the chain; equal times are allowed.
- With no `--previous`, `--previous-sha256` or `--first`, `seal` keeps the pack's current link
  (null when there is none) rather than guessing.
- The committed sample key is public by design; the README and test say so.

## Follow-ups

- Wire `add_seal_parsers` into `backend/evidence/__main__.py` after #35, #36 and #43 merge, and
  link this page from docs/evidence-pack.md ("Integrity and canonicalization").
- PDF rendering and a pack bundle with raw logs (rest of TRC-28; needs a dependency decision).
- TRC-29: a GitHub Action that runs `verify-chain --expect-head-commit $HEAD` and blocks merge.
- Optional DSSE / in-toto export of the same signed payload; keyless signing via GitHub OIDC.
