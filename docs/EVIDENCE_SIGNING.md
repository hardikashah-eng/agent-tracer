# Signed, hash-chained evidence packs

An [evidence pack](evidence-pack.md) records one AI-assisted change. Its
`integrity.content_sha256` shows whether the content changed, but anyone who edits a pack can
recompute it. This page covers the next layer (TRC-28, JSON part):

- **Signatures.** Ed25519 signatures in `integrity.signatures[]` tie a pack to a key you trust,
  such as the key your CI holds.
- **A chain per pull request.** Each push gets a new pack whose
  `integrity.previous_pack_sha256` is the previous pack's `content_sha256` (null for the first).
  A reviewer can then see every pack the pull request produced, in order, and notice one that was
  removed, replaced or added from elsewhere.

Everything here uses only schema v0 fields, so signed packs still validate against the pinned
schema, and verification needs nothing beyond Python.

## Quick start

```bash
# once: a signing key (private JWK written with mode 0600) and its public key
python -m backend.evidence.seal keygen -o ci-key.jwk          # also writes ci-key.pub.jwk

# first push of the pull request
python -m backend.evidence.seal seal pack.json --first --key ci-key.jwk -o pr-412-1.json

# every later push: point at the pack before it
python -m backend.evidence.seal seal next.json --previous pr-412-1.json --key ci-key.jwk -o pr-412-2.json

# review or merge time: check every pack of the pull request, in any order
python -m backend.evidence.seal verify-chain pr-412-*.json --public-key ci-key.pub.jwk \
  --expect-head-commit "$HEAD_SHA"
```

Try it on the committed sample:

```bash
python -m backend.evidence.seal verify-chain examples/evidence/chain/pr-412-*.json \
  --public-key examples/evidence/chain/sample-signer.pub.jwk
```

Exit codes: 0 everything verified, 1 a pack or the chain failed, 2 unreadable input or bad usage.
`--format json` prints the full report.

## What `seal` does

1. Computes `content_sha256` over the pack (canonicalization `agent-tracer-c14n-v0`).
2. Sets `previous_pack_sha256`: from `--previous PACK` (which must itself be sealed, valid, for
   the same repository and pull request, and not newer), from `--previous-sha256 HEX`, to null with
   `--first`, or keeps the pack's current value when none is given.
3. Signs with each `--key` (repeat it to co-sign). Signatures that still cover the same digest and
   link are kept, so a second signer can add theirs later; when the content or link changed, old
   signatures no longer apply and are dropped.
4. Refuses to write a pack that would not validate.

`--unsigned` seals and chains without signing; without `--key` or `--unsigned`, `seal` stops so a
pack is never left unsigned by accident.

## What `verify-chain` checks

For each pack:

- it validates against schema v0, including the content digest;
- it is sealed;
- every signature from a trusted key verifies, and at least one does (unless `--no-signatures`).
  Signatures from keys you did not pass are listed as `untrusted` and do not count.

For the set:

- the packs form exactly one chain: no fork (two packs after the same one), no gap, no loop, no
  duplicate;
- the first pack starts the chain (`previous_pack_sha256: null`), unless `--allow-partial`;
- all packs are for the same repository and pull request number;
- each pack was created no earlier than the one before it;
- with `--expect-head-commit SHA`, the last pack is for that commit.

## What a signature covers

Scheme `agent-tracer-sig-v0`. The signed bytes are the line
`agent-tracer/evidence-pack/signature/v0` and a newline, followed by the canonical JSON (sorted
keys, `,` and `:` separators, UTF-8) of:

| Key | Value |
|---|---|
| `format` | `agent-tracer/evidence-pack` |
| `scheme` | `agent-tracer-sig-v0` |
| `canonicalization` | from `integrity` |
| `content_sha256` | from `integrity`; covers every field outside `integrity` |
| `previous_pack_sha256` | from `integrity`; the chain link, which the content digest does not cover |
| `algorithm`, `key_id`, `signed_at` | from the signature entry itself |

So editing the content, the chain link, the signing time or the key ID breaks the signature.
`value` is the 64-byte Ed25519 signature in base64url without padding.

## Keys

Keys are JSON Web Keys (RFC 8037, `kty: OKP`, `crv: Ed25519`). `key_id` is `ed25519:` and the
first 32 hex digits of the SHA-256 of the public key, and it is checked against the key, so a
label cannot point at the wrong key.

- Trust comes only from `--public-key` files you pass. A pack cannot vouch for its own key.
- Keep the private key in your CI's secret store, never in the repository. `keygen` writes it
  with mode 0600 and never overwrites a file; `seal` warns when a key file is readable by others.
- Rotating a key: sign new packs with the new key and pass both public keys to `verify-chain`
  while old packs are still under review.

## Signer implementation

Verification is pure Python (RFC 8032, tested against its vectors), so a reviewer needs nothing
extra. Signing uses the `cryptography` package when it is installed, because its OpenSSL signer
runs in constant time, and otherwise falls back to the same pure-Python code, which gives
identical signatures but is **not hardened against timing side channels**. That is fine for a CI
runner or a laptop signing its own packs; for a shared signing service, install `cryptography`.
`seal` prints which signer it used.

## Python API

```python
from backend.evidence.seal import SigningKey, load_signing_key, seal, trusted_keys, verify_chain

key = load_signing_key('ci-key.jwk')
first = seal(pack, keys=[key], previous=None)
second = seal(next_pack, keys=[key], previous=first)
report = verify_chain([('1.json', first), ('2.json', second)], trusted_keys(['ci-key.pub.jwk']))
assert report['ok']
```

## Not yet

- The PDF pack and a bundle that carries the raw logs the pack's hashes point to (rest of
  TRC-28).
- `agent-tracer evidence seal|verify-chain`: the subcommands live in
  `backend/evidence/seal.py` (`add_seal_parsers`) and join `agent-tracer evidence` once the open
  evidence CLI changes have merged. Until then use `python -m backend.evidence.seal`.
- Keyless signing (Sigstore or GitHub OIDC) and hardware-held keys.
- The GitHub Action that blocks a merge when the chain is missing or broken (TRC-29).
