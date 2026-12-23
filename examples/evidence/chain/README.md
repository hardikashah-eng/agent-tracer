# Sample chain: two signed packs for one pull request

- `pr-412-push-1.json`: the pack for the first push (the content of `../full.json`), first in the
  chain (`previous_pack_sha256: null`).
- `pr-412-push-2.json`: the pack for a second push that adds commit `8c1d2e3…`; its
  `previous_pack_sha256` is the first pack's `content_sha256`.
- `sample-signer.pub.jwk`: the public key that signed both.

```bash
python -m backend.evidence.seal verify-chain examples/evidence/chain/pr-412-*.json \
  --public-key examples/evidence/chain/sample-signer.pub.jwk
```

The signing key is derived from a fixed, published seed in `tests/test_evidence_seal.py` so the
samples regenerate byte for byte. Anyone can sign with it: it is for tests and docs only, never a
key to trust for real packs.
