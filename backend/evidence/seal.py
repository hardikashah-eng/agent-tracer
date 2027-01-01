"""Signed, hash-chained evidence packs (TRC-28, JSON part).

One pull request gets one chain of packs: a new pack for each push, each sealed with its
``integrity.content_sha256``, pointing at the previous pack through
``integrity.previous_pack_sha256`` (null for the first), and signed with Ed25519 keys. Everything
here reads and writes only schema v0 fields, so packs stay valid under the pinned schema.

    python -m backend.evidence.seal keygen -o ci-key.jwk            # private key (0600) + ci-key.pub.jwk
    python -m backend.evidence.seal seal pack.json --first --key ci-key.jwk -o pack-1.json
    python -m backend.evidence.seal seal next.json --previous pack-1.json --key ci-key.jwk -o pack-2.json
    python -m backend.evidence.seal verify-chain pack-*.json --public-key ci-key.pub.jwk

What a signature covers (``agent-tracer-sig-v0``): the domain line ``SIGNATURE_DOMAIN`` followed by
the canonical JSON of the pack's format, canonicalization, ``content_sha256``,
``previous_pack_sha256``, and the signature's own ``algorithm``, ``key_id`` and ``signed_at``. The
content digest already covers every field outside ``integrity``, so the signature binds the whole
pack plus its place in the chain.

Trust comes only from the public keys the verifier passes in. A key named inside a pack is never
trusted on its own word.

Exit codes: 0 ok, 1 a pack or the chain failed verification, 2 unreadable input or bad usage.
"""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import os
import re
import secrets
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import ed25519
from .pack import CANONICALIZATION, FORMAT, PackError, _when, load_pack, pack_digest, validate_pack

ALGORITHM = 'ed25519'
SIGNATURE_SCHEME = 'agent-tracer-sig-v0'
SIGNATURE_DOMAIN = b'agent-tracer/evidence-pack/signature/v0\n'
_HEX64 = re.compile(r'^[0-9a-f]{64}$')
_KEEP = object()


class SealError(ValueError):
    """A pack could not be sealed or signed as asked (invalid pack, wrong previous pack, bad key)."""


# --- keys -----------------------------------------------------------------------------------------------------------

def _b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _unb64u(text: str) -> bytes:
    if not isinstance(text, str) or not re.fullmatch(r'[A-Za-z0-9_-]*', text):
        raise ValueError('not base64url without padding')
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def key_id(public: bytes) -> str:
    """``ed25519:`` and the first 32 hex digits (128 bits) of the public key's SHA-256."""
    return f'{ALGORITHM}:' + hashlib.sha256(public).hexdigest()[:32]


class SigningKey:
    def __init__(self, seed: bytes):
        self.seed = bytes(seed)
        self.public = ed25519.public_key(self.seed)
        self.key_id = key_id(self.public)

    @classmethod
    def generate(cls) -> 'SigningKey':
        return cls(secrets.token_bytes(32))

    def sign(self, message: bytes) -> bytes:
        return ed25519.sign(self.seed, message)

    def private_jwk(self) -> dict:
        return {'kty': 'OKP', 'crv': 'Ed25519', 'x': _b64u(self.public), 'd': _b64u(self.seed), 'kid': self.key_id}

    def public_jwk(self) -> dict:
        return public_jwk(self.public)


def public_jwk(public: bytes) -> dict:
    """RFC 8037 JWK for an Ed25519 public key, with ``kid`` set to ``key_id``."""
    return {'kty': 'OKP', 'crv': 'Ed25519', 'x': _b64u(public), 'kid': key_id(public)}


def _read_jwk(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise SealError(f'cannot read key {path}: {exc}') from exc
    if not isinstance(data, dict) or data.get('kty') != 'OKP' or data.get('crv') != 'Ed25519':
        raise SealError(f'{path}: not an Ed25519 JWK (kty OKP, crv Ed25519)')
    return data


def _check_kid(data: dict, public: bytes, path) -> None:
    if 'kid' in data and data['kid'] != key_id(public):
        raise SealError(f"{path}: kid {data['kid']!r} does not match the key ({key_id(public)})")


def load_signing_key(path) -> SigningKey:
    data = _read_jwk(path)
    try:
        key = SigningKey(_unb64u(data.get('d', '')))
    except ValueError as exc:
        raise SealError(f'{path}: no usable private key ("d"): {exc}') from exc
    if 'x' in data:
        try:
            declared = _unb64u(data['x'])
        except ValueError as exc:
            raise SealError(f'{path}: bad "x": {exc}') from exc
        if declared != key.public:
            raise SealError(f'{path}: "x" is not the public key of "d"')
    _check_kid(data, key.public, path)
    return key


def load_public_key(path) -> bytes:
    """The public half of a JWK file; a private JWK is accepted and only its ``x`` is used."""
    data = _read_jwk(path)
    try:
        public = _unb64u(data.get('x', ''))
    except ValueError as exc:
        raise SealError(f'{path}: bad "x": {exc}') from exc
    if len(public) != 32 or ed25519._decompress(public) is None:
        raise SealError(f'{path}: "x" is not an Ed25519 public key')
    _check_kid(data, public, path)
    return public


def trusted_keys(paths) -> dict[str, bytes]:
    return {key_id(pub): pub for pub in (load_public_key(p) for p in paths)}


def key_file_is_private(path) -> bool:
    """False when a POSIX key file can be read by group or others."""
    if os.name != 'posix':
        return True
    return not (Path(path).stat().st_mode & 0o077)


def write_keypair(private_path, public_path=None, key: SigningKey | None = None) -> SigningKey:
    """Write a new private JWK (mode 0600, never over an existing file) and its public JWK."""
    key = key or SigningKey.generate()
    private_path = Path(private_path)
    public_path = Path(public_path) if public_path else private_path.with_name(
        (private_path.stem if private_path.suffix == '.jwk' else private_path.name) + '.pub.jwk')
    if public_path.resolve() == private_path.resolve():
        raise SealError('the public key file must differ from the private key file')
    for p in (private_path, public_path):
        if p.exists():
            raise SealError(f'{p} exists; refusing to overwrite a key')
    fd = os.open(private_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        fh.write(json.dumps(key.private_jwk(), indent=2) + '\n')
    public_path.write_text(json.dumps(key.public_jwk(), indent=2) + '\n', encoding='utf-8')
    return key


# --- signing --------------------------------------------------------------------------------------------------------

def _core(integrity: dict) -> dict:
    return {'canonicalization': integrity.get('canonicalization'),
            'content_sha256': integrity.get('content_sha256'),
            'previous_pack_sha256': integrity.get('previous_pack_sha256')}


def signing_payload(integrity: dict, signature: dict) -> bytes:
    """The exact bytes an ``agent-tracer-sig-v0`` signature signs."""
    body = dict(_core(integrity), format=FORMAT, scheme=SIGNATURE_SCHEME, algorithm=signature.get('algorithm'),
                key_id=signature.get('key_id'), signed_at=signature.get('signed_at'))
    return SIGNATURE_DOMAIN + json.dumps(body, sort_keys=True, separators=(',', ':'),
                                         ensure_ascii=False).encode('utf-8')


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace('+00:00', 'Z')


def _pr_identity(pack: dict):
    change = pack.get('change') if isinstance(pack.get('change'), dict) else {}
    pr = change.get('pull_request') if isinstance(change.get('pull_request'), dict) else {}
    return change.get('repository'), pr.get('number')


def _describe(identity) -> str:
    repo, number = identity
    return f'{repo} pull request #{number}' if number is not None else f'{repo} (no pull request)'


def _sealed_digest(pack: dict, what: str) -> str:
    """The content digest of a pack that must already be sealed and valid."""
    integrity = pack.get('integrity')
    if not isinstance(integrity, dict) or not isinstance(integrity.get('content_sha256'), str):
        raise SealError(f'{what} is not sealed (no integrity.content_sha256)')
    errors = validate_pack(pack)
    if errors:
        raise SealError(f'{what} is not a valid evidence pack: ' + '; '.join(errors[:3]))
    return integrity['content_sha256']


def seal(pack: dict, *, keys=(), previous=_KEEP, signed_at: str | None = None) -> dict:
    """A sealed, signed copy of ``pack``.

    ``previous``: a sealed pack dict (the one before this in the same pull request's chain), its
    ``content_sha256`` as a hex string, ``None`` for the first pack, or omitted to keep what the pack
    already says (``None`` if nothing). Existing signatures are kept only when the digest and the
    chain link are unchanged, so a second signer can co-sign; otherwise they no longer apply and are
    dropped. A pack that would not validate is refused rather than signed.
    """
    if not isinstance(pack, dict):
        raise SealError('an evidence pack must be a JSON object')
    out = copy.deepcopy(pack)
    old = out.get('integrity') if isinstance(out.get('integrity'), dict) else {}
    if previous is _KEEP:
        prev_sha = old.get('previous_pack_sha256')
    elif previous is None:
        prev_sha = None
    elif isinstance(previous, str):
        if not _HEX64.match(previous):
            raise SealError('previous pack digest must be 64 lowercase hex digits')
        prev_sha = previous
    elif isinstance(previous, dict):
        prev_sha = _sealed_digest(previous, 'the previous pack')
        if _pr_identity(previous) != _pr_identity(out):
            raise SealError(f'the previous pack is for {_describe(_pr_identity(previous))}, '
                            f'this one is for {_describe(_pr_identity(out))}; a chain covers one pull request')
        a, b = _when(previous.get('created_at')), _when(out.get('created_at'))
        if a is not None and b is not None and b < a:
            raise SealError('this pack was created before the previous pack')
    else:
        raise SealError('previous must be a pack, a digest, None or omitted')
    try:
        digest = pack_digest(out)
    except ValueError as exc:
        raise SealError(f'content cannot be canonicalized: {exc}') from exc
    if prev_sha == digest:
        raise SealError('a pack cannot follow itself')
    integrity = {k: v for k, v in old.items() if k not in ('canonicalization', 'content_sha256',
                                                           'previous_pack_sha256', 'signatures')}
    integrity.update(canonicalization=CANONICALIZATION, content_sha256=digest, previous_pack_sha256=prev_sha)
    kept = []
    if _core(old) == _core(integrity) and isinstance(old.get('signatures'), list):
        kept = [s for s in old['signatures'] if isinstance(s, dict)]
    when = signed_at or _now()
    for key in keys:
        sig = {'key_id': key.key_id, 'algorithm': ALGORITHM, 'signed_at': when}
        sig['value'] = _b64u(key.sign(signing_payload(integrity, sig)))
        kept = [s for s in kept if s.get('key_id') != key.key_id] + [sig]
    if kept:
        integrity['signatures'] = kept
    out['integrity'] = integrity
    errors = validate_pack(out)
    if errors:
        raise SealError('refusing to seal an invalid pack: ' + '; '.join(errors[:5]))
    return out


# --- verification ---------------------------------------------------------------------------------------------------

def check_signatures(pack: dict, trusted: dict[str, bytes]) -> list[dict]:
    """One result per signature: valid, invalid (trusted key, bad signature), untrusted, unsupported."""
    integrity = pack.get('integrity') if isinstance(pack.get('integrity'), dict) else {}
    results = []
    for sig in integrity.get('signatures') or []:
        if not isinstance(sig, dict):
            continue
        kid, alg = sig.get('key_id'), sig.get('algorithm')
        if alg != ALGORITHM:
            status = 'unsupported'
        elif kid not in trusted:
            status = 'untrusted'
        else:
            try:
                raw = _unb64u(sig.get('value', ''))
            except ValueError:
                raw = b''
            ok = ed25519.verify(trusted[kid], signing_payload(integrity, sig), raw)
            status = 'valid' if ok else 'invalid'
        results.append({'key_id': kid, 'algorithm': alg, 'signed_at': sig.get('signed_at'), 'status': status})
    return results


def _order(entries):
    """Order packs by their chain links. Returns (ordered entries or None, problems)."""
    problems, by_digest = [], {}
    for e in entries:
        d = e['content_sha256']
        if d in by_digest:
            problems.append(f"{e['name']} and {by_digest[d]['name']} are the same pack (content {d[:12]}…)")
        else:
            by_digest[d] = e
    children = {}
    for e in by_digest.values():
        children.setdefault(e['previous_pack_sha256'], []).append(e)
    for parent, kids in children.items():
        if len(kids) > 1:
            where = 'the start' if parent is None or parent not in by_digest else by_digest[parent]['name']
            problems.append(f"the chain forks after {where}: {', '.join(k['name'] for k in kids)}")
    roots = [e for e in by_digest.values() if e['previous_pack_sha256'] not in by_digest]
    if not roots:
        problems.append('the packs form a loop; no pack starts the chain')
    elif len(roots) > 1:
        problems.append('the packs do not form one chain; it starts at ' + ', '.join(r['name'] for r in roots)
                        + ' (a pack is missing or belongs to another chain)')
    if problems:
        return None, problems
    ordered, current = [], roots[0]
    while current is not None:
        ordered.append(current)
        kids = children.get(current['content_sha256'], [])
        current = kids[0] if kids else None
    if len(ordered) != len(by_digest):
        return None, ['the packs do not form one chain']
    return ordered, []


def verify_chain(packs, trusted: dict[str, bytes] | None = None, *, require_signatures: bool = True,
                 allow_partial: bool = False, expect_head_commit: str | None = None) -> dict:
    """Check each pack and the links between them.

    ``packs`` is a list of ``(name, pack)`` in any order; the result lists them in chain order.
    Every pack must be valid and sealed; with ``require_signatures`` each needs a valid signature
    from one of ``trusted`` (key_id → public key). The first pack must start the chain (previous
    null) unless ``allow_partial``. All packs must be for the same repository and pull request,
    created in order, and ``expect_head_commit`` (if given) must be the last pack's head commit.
    """
    trusted = trusted or {}
    entries, sealed = [], []
    for name, pack in packs:
        integrity = pack.get('integrity') if isinstance(pack, dict) and isinstance(pack.get('integrity'), dict) else {}
        change = pack.get('change') if isinstance(pack, dict) and isinstance(pack.get('change'), dict) else {}
        entry = {'name': name, 'pack_id': pack.get('pack_id') if isinstance(pack, dict) else None,
                 'content_sha256': integrity.get('content_sha256'),
                 'previous_pack_sha256': integrity.get('previous_pack_sha256'),
                 'head_commit': change.get('head_commit'), 'errors': [], 'signatures': []}
        entry['errors'] += validate_pack(pack)
        if not isinstance(entry['content_sha256'], str):
            entry['errors'].append('not sealed: no integrity.content_sha256')
        if isinstance(pack, dict):
            entry['signatures'] = check_signatures(pack, trusted)
        statuses = [s['status'] for s in entry['signatures']]
        for s in entry['signatures']:
            if s['status'] == 'invalid':
                entry['errors'].append(f"signature by {s['key_id']} does not verify")
        if require_signatures and 'valid' not in statuses:
            entry['errors'].append('no valid signature from a trusted key')
        entries.append(entry)
        if isinstance(entry['content_sha256'], str):
            sealed.append((entry, pack))
    chain_errors = []
    ordered = None
    if len(sealed) == len(entries) and entries:
        ordered, chain_errors = _order(entries)
    elif not entries:
        chain_errors.append('no packs given')
    if ordered:
        first = ordered[0]
        if first['previous_pack_sha256'] is not None and not allow_partial:
            chain_errors.append(f"{first['name']} points to a previous pack ({first['previous_pack_sha256'][:12]}…) "
                                'that was not given; pass every pack of the pull request, or --allow-partial')
        pack_by_name = {e['name']: p for e, p in sealed}
        identities = {_pr_identity(pack_by_name[e['name']]) for e in ordered}
        if len(identities) > 1:
            chain_errors.append('the packs are for different changes: '
                                + '; '.join(sorted(_describe(i) for i in identities)))
        for before, after in zip(ordered, ordered[1:]):
            a = _when(pack_by_name[before['name']].get('created_at'))
            b = _when(pack_by_name[after['name']].get('created_at'))
            if a is not None and b is not None and b < a:
                chain_errors.append(f"{after['name']} was created before {before['name']}, which it follows")
        if expect_head_commit and ordered[-1]['head_commit'] != expect_head_commit:
            chain_errors.append(f"the last pack ({ordered[-1]['name']}) is for commit {ordered[-1]['head_commit']}, "
                                f'not the expected head {expect_head_commit}')
    listed = ordered or entries
    ok = not chain_errors and not any(e['errors'] for e in entries)
    identity = _pr_identity(pack_by_name[ordered[0]['name']]) if ordered else (None, None)
    return {'ok': ok, 'repository': identity[0], 'pull_request': identity[1], 'packs': listed,
            'chain_errors': chain_errors, 'ordered': ordered is not None}


# --- CLI ------------------------------------------------------------------------------------------------------------

def _keygen(args) -> int:
    try:
        key = write_keypair(args.output, args.public_output)
    except (SealError, OSError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    print(key.key_id)
    print(f'private key: {args.output} (keep it secret; store it as a CI secret, never in the repository)',
          file=sys.stderr)
    return 0


def _seal(args) -> int:
    try:
        pack = load_pack(args.pack)
        if args.first:
            previous = None
        elif args.previous:
            previous = load_pack(args.previous)
        elif args.previous_sha256:
            previous = args.previous_sha256
        else:
            previous = _KEEP
        keys = []
        for path in args.key or []:
            if not key_file_is_private(path):
                print(f'warning: {path} can be read by other users; chmod 600 it', file=sys.stderr)
            keys.append(load_signing_key(path))
        if not keys and not args.unsigned:
            print('error: give --key to sign, or --unsigned to only seal and chain', file=sys.stderr)
            return 2
        sealed = seal(pack, keys=keys, previous=previous, signed_at=args.signed_at)
    except (PackError, SealError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    text = json.dumps(sealed, indent=2, ensure_ascii=False) + '\n'
    if args.output:
        Path(args.output).write_text(text, encoding='utf-8')
    else:
        sys.stdout.write(text)
    integrity = sealed['integrity']
    prev = integrity['previous_pack_sha256']
    print(f"sealed {integrity['content_sha256']}; previous: {prev or 'none (first pack)'}; "
          f"signatures: {', '.join(s['key_id'] for s in integrity.get('signatures', [])) or 'none'}"
          f'; signer: {ed25519.backend()}', file=sys.stderr)
    return 0


def _verify(args) -> int:
    try:
        trusted = trusted_keys(args.public_key or [])
        packs = [(path, load_pack(path)) for path in args.packs]
    except (PackError, SealError) as exc:
        print(f'error: {exc}', file=sys.stderr)
        return 2
    if not trusted and not args.no_signatures:
        print('error: give --public-key for the trusted signer(s), or --no-signatures to check only the chain',
              file=sys.stderr)
        return 2
    report = verify_chain(packs, trusted, require_signatures=not args.no_signatures,
                          allow_partial=args.allow_partial, expect_head_commit=args.expect_head_commit)
    if args.format == 'json':
        print(json.dumps(report, indent=2))
        return 0 if report['ok'] else 1
    subject = _describe((report['repository'], report['pull_request'])) if report['repository'] else 'the packs'
    print(f"chain of {len(report['packs'])} pack(s) for {subject}: {'OK' if report['ok'] else 'FAILED'}")
    for i, e in enumerate(report['packs'], 1):
        sigs = ', '.join(f"{s['key_id']} ({s['status']})" for s in e['signatures']) or 'unsigned'
        digest = (e['content_sha256'] or 'unsealed')[:16]
        print(f"  {i}. {e['name']}  {e['pack_id']}  sha256 {digest}…  {sigs}")
        for err in e['errors']:
            print(f'     error: {err}')
    for err in report['chain_errors']:
        print(f'  chain error: {err}')
    return 0 if report['ok'] else 1


def add_seal_parsers(sub) -> None:
    """Add ``keygen``, ``seal`` and ``verify-chain`` to an argparse subparsers object."""
    k = sub.add_parser('keygen', help='create an Ed25519 signing key (private JWK, mode 0600) and its public JWK')
    k.add_argument('-o', '--output', required=True, help='private key file to create')
    k.add_argument('--public-output', help='public key file (default: <output stem>.pub.jwk)')
    s = sub.add_parser('seal', help='fill integrity, link to the previous pack and sign')
    s.add_argument('pack', metavar='PACK')
    s.add_argument('-o', '--output', help='write the sealed pack here (default: stdout)')
    prev = s.add_mutually_exclusive_group()
    prev.add_argument('--first', action='store_true', help='this pack starts the pull request\'s chain')
    prev.add_argument('--previous', metavar='PACK', help='the sealed pack this one follows')
    prev.add_argument('--previous-sha256', metavar='HEX', help='content_sha256 of the pack this one follows')
    s.add_argument('--key', action='append', metavar='JWK', help='private key to sign with (repeat to co-sign)')
    s.add_argument('--unsigned', action='store_true', help='seal and chain without signing')
    s.add_argument('--signed-at', help='RFC 3339 time to record as signed_at (default: now, UTC)')
    v = sub.add_parser('verify-chain', help='verify signatures and links of one pull request\'s packs')
    v.add_argument('packs', nargs='+', metavar='PACK', help='every sealed pack of the pull request, any order')
    v.add_argument('--public-key', action='append', metavar='JWK', help='trusted signer public key (repeatable)')
    v.add_argument('--no-signatures', action='store_true', help='check the chain and digests only')
    v.add_argument('--allow-partial', action='store_true', help='the first pack given may follow one not given')
    v.add_argument('--expect-head-commit', metavar='SHA', help='the last pack must be for this commit')
    v.add_argument('--format', choices=('text', 'json'), default='text')


def run_seal(args) -> int:
    return {'keygen': _keygen, 'seal': _seal, 'verify-chain': _verify}[args.action](args)


def build_parser(prog: str = 'python -m backend.evidence.seal') -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=prog, description='Sign and hash-chain evidence packs, and verify them.')
    add_seal_parsers(parser.add_subparsers(dest='action', required=True))
    return parser


def main(argv=None, prog: str = 'python -m backend.evidence.seal') -> int:
    return run_seal(build_parser(prog).parse_args(argv))


if __name__ == '__main__':
    raise SystemExit(main())
