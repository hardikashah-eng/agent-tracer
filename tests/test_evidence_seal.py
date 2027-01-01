"""TRC-28 (JSON part): Ed25519 signatures and hash-chained evidence packs per pull request."""
import copy
import hashlib
import json
import os
from pathlib import Path

import pytest

from backend.evidence import ed25519, load_pack, pack_digest, validate_pack
from backend.evidence.seal import (
    SIGNATURE_DOMAIN,
    SealError,
    SigningKey,
    check_signatures,
    key_id,
    load_public_key,
    load_signing_key,
    main as seal_cli,
    public_jwk,
    seal,
    signing_payload,
    trusted_keys,
    verify_chain,
    write_keypair,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / 'examples' / 'evidence'
CHAIN = SAMPLES / 'chain'
# Published test-only key for the committed samples. Anyone can derive it: never trust it for real packs.
TEST_SEED = hashlib.sha256(b'agent-tracer evidence chain sample key - public, test only').digest()
SIGNED_AT = '2026-12-21T15:00:00Z'
NEW_HEAD = '8c1d2e3f405162738495a6b7c8d9e0f1a2b3c4d5'

# RFC 8032 section 7.1, tests 1 to 3: secret key, public key, message, signature.
RFC8032 = [
    ('9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60',
     'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a', '',
     'e5564300c360ac729086e2cc806e828a84877f1eb8e5d974d873e065224901555fb8821590a33bacc61e39701cf9b46bd25bf5f0595bbe24655141438e7a100b'),
    ('4ccd089b28ff96da9db6c346ec114e0f5b8a319f35aba624da8cf6ed4fb8a6fb',
     '3d4017c3e843895a92b70aa74d1b7ebc9c982ccf2ec4968cc0cd55f12af4660c', '72',
     '92a009a9f0d4cab8720e820b5f642540a2b27b5416503f8fb3762223ebdb69da085ac1e43e15996e458f3613d0f11d8c387b2eaeb4302aeeb00d291612bb0c00'),
    ('c5aa8df43f9f837bedb7442f31dcb7b166d38535076f094b85ce3a2e0b4458f7',
     'fc51cd8e6218a1a38da47ed00230f0580816ed13ba3303ac5deb911548908025', 'af82',
     '6291d657deec24024827e69c3abe01a30ce548a284743a445e3680d7db5ac3ac18ff9b538d16f290ae67f760984dc6594a7c15e9716ed28dc027beceea1ec40a'),
]


def unsealed(name='full', **changes):
    pack = load_pack(SAMPLES / f'{name}.json')
    pack.pop('integrity', None)
    pack.update(changes)
    return pack


def next_push(pack, pack_id='ep-2026-12-21-brake-clamp-push-2', created_at='2026-12-21T14:05:00Z'):
    """The pack a second push to the same pull request would produce."""
    out = copy.deepcopy(pack)
    out.pop('integrity', None)
    out['pack_id'], out['created_at'] = pack_id, created_at
    out['change']['head_commit'] = NEW_HEAD
    out['change']['commits'] = out['change']['commits'] + [{
        'sha': NEW_HEAD, 'message': 'Saturate negative torque requests too\n\nReview follow-up for SWR-101.',
        'author': 'claude-code (started by a.engineer)', 'authored_at': '2026-12-21T13:58:10Z',
        'requirement_ids': ['SWR-101']}]
    return out


@pytest.fixture(scope='module')
def key():
    return SigningKey(TEST_SEED)


@pytest.fixture(scope='module')
def other_key():
    return SigningKey(hashlib.sha256(b'second signer').digest())


@pytest.fixture()
def chain(key):
    first = seal(unsealed(), keys=[key], previous=None, signed_at=SIGNED_AT)
    second = seal(next_push(first), keys=[key], previous=first, signed_at=SIGNED_AT)
    third = seal(next_push(second, 'ep-push-3', '2026-12-21T16:00:00Z'), keys=[key], previous=second,
                 signed_at=SIGNED_AT)
    return first, second, third


def trust(*keys):
    return {k.key_id: k.public for k in keys}


# --- Ed25519 --------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize('seed,pub,msg,sig', RFC8032)
def test_rfc8032_vectors(seed, pub, msg, sig):
    seed, pub, msg, sig = map(bytes.fromhex, (seed, pub, msg, sig))
    assert ed25519.public_key(seed) == pub
    assert ed25519.sign_pure(seed, msg) == sig
    assert ed25519.sign(seed, msg) == sig
    assert ed25519.verify(pub, msg, sig)
    assert not ed25519.verify(pub, msg + b'!', sig)


def test_verify_is_strict():
    seed, pub, msg, sig = map(bytes.fromhex, RFC8032[1])
    flipped = bytearray(sig)
    flipped[10] ^= 1
    assert not ed25519.verify(pub, msg, bytes(flipped))
    big_s = int.from_bytes(sig[32:], 'little') + ed25519._L  # same point, non-canonical S
    assert not ed25519.verify(pub, msg, sig[:32] + big_s.to_bytes(32, 'little'))
    non_canonical_y = (ed25519._P + 1).to_bytes(32, 'little')  # y >= p
    assert ed25519._decompress(non_canonical_y) is None
    assert not ed25519.verify(non_canonical_y, msg, sig)
    assert not ed25519.verify(pub[:31], msg, sig)
    assert not ed25519.verify(pub, msg, sig[:63])
    assert not ed25519.verify('not bytes', msg, sig)


def test_bad_seed_is_refused():
    with pytest.raises(ValueError):
        ed25519.sign(b'short', b'm')
    with pytest.raises(ValueError):
        ed25519.public_key(b'x' * 33)


def test_pure_python_and_cryptography_agree():
    pytest.importorskip('cryptography')
    assert ed25519.backend() == 'cryptography'
    for i in range(5):
        seed = hashlib.sha256(bytes([i])).digest()
        msg = os.urandom(i * 37)
        assert ed25519.sign(seed, msg) == ed25519.sign_pure(seed, msg)


def test_backend_falls_back_without_cryptography(monkeypatch):
    import builtins
    real_import = builtins.__import__

    def no_cryptography(name, *args, **kwargs):
        if name.startswith('cryptography'):
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, '__import__', no_cryptography)
    seed, pub, msg, sig = map(bytes.fromhex, RFC8032[2])
    assert ed25519.backend() == 'pure-python'
    assert ed25519.sign(seed, msg) == sig


# --- keys -----------------------------------------------------------------------------------------------------------

def test_key_id_is_the_public_key_fingerprint(key):
    assert key.key_id == 'ed25519:' + hashlib.sha256(key.public).hexdigest()[:32]
    assert key_id(key.public) == key.key_id == public_jwk(key.public)['kid']


def test_keygen_writes_private_key_owner_only_and_never_overwrites(tmp_path):
    k = write_keypair(tmp_path / 'ci.jwk')
    private, public = tmp_path / 'ci.jwk', tmp_path / 'ci.pub.jwk'
    if os.name == 'posix':
        assert private.stat().st_mode & 0o777 == 0o600
    assert load_signing_key(private).key_id == k.key_id
    assert load_public_key(public) == k.public == load_public_key(private)
    assert 'd' not in json.loads(public.read_text())
    with pytest.raises(SealError, match='refusing to overwrite'):
        write_keypair(private)


def test_key_files_are_checked(tmp_path, key, other_key):
    def write(name, data):
        (tmp_path / name).write_text(json.dumps(data))
        return tmp_path / name

    mixed = dict(key.private_jwk(), x=other_key.private_jwk()['x'])
    with pytest.raises(SealError, match='"x" is not the public key'):
        load_signing_key(write('mixed.jwk', mixed))
    with pytest.raises(SealError, match='kid'):
        load_public_key(write('kid.jwk', dict(key.public_jwk(), kid='ed25519:somebody-else')))
    with pytest.raises(SealError, match='not an Ed25519 JWK'):
        load_public_key(write('rsa.jwk', {'kty': 'RSA', 'n': 'x', 'e': 'AQAB'}))
    with pytest.raises(SealError, match='no usable private key'):
        load_signing_key(write('pub.jwk', key.public_jwk()))
    with pytest.raises(SealError, match='not an Ed25519 public key'):
        load_public_key(write('short.jwk', {'kty': 'OKP', 'crv': 'Ed25519', 'x': 'AAAA'}))
    with pytest.raises(SealError, match='cannot read key'):
        load_public_key(tmp_path / 'missing.jwk')


# --- seal -----------------------------------------------------------------------------------------------------------

def test_seal_fills_integrity_and_signs(key):
    pack = unsealed()
    sealed = seal(pack, keys=[key], previous=None, signed_at=SIGNED_AT)
    integrity = sealed['integrity']
    assert integrity['content_sha256'] == pack_digest(pack)
    assert integrity['previous_pack_sha256'] is None
    assert [s['key_id'] for s in integrity['signatures']] == [key.key_id]
    assert validate_pack(sealed) == []
    assert check_signatures(sealed, trust(key)) == [
        {'key_id': key.key_id, 'algorithm': 'ed25519', 'signed_at': SIGNED_AT, 'status': 'valid'}]
    assert 'integrity' not in pack  # the input is not changed
    assert seal(pack, keys=[key], previous=None, signed_at=SIGNED_AT) == sealed  # deterministic


def test_signature_covers_the_chain_link_and_its_own_metadata(key, other_key):
    sealed = seal(unsealed(), keys=[key], previous=None, signed_at=SIGNED_AT)
    payload = signing_payload(sealed['integrity'], sealed['integrity']['signatures'][0])
    assert payload.startswith(SIGNATURE_DOMAIN)
    body = json.loads(payload[len(SIGNATURE_DOMAIN):])
    assert body['content_sha256'] == sealed['integrity']['content_sha256'] and body['previous_pack_sha256'] is None
    edits = {
        'previous_pack_sha256': lambda i: i.update(previous_pack_sha256='b' * 64),
        'signed_at': lambda i: i['signatures'][0].update(signed_at='2027-01-01T00:00:00Z'),
        'key_id': lambda i: i['signatures'][0].update(key_id=other_key.key_id),
    }
    for name, edit in edits.items():
        forged = copy.deepcopy(sealed)
        edit(forged['integrity'])
        assert validate_pack(forged) == [], name  # the digest alone does not see these edits
        statuses = {s['status'] for s in check_signatures(forged, trust(key, other_key))}
        assert statuses == {'invalid'}, name


def test_cosigning_keeps_signatures_and_new_content_drops_them(key, other_key):
    first = seal(unsealed(), keys=[key], previous=None, signed_at=SIGNED_AT)
    both = seal(first, keys=[other_key], signed_at=SIGNED_AT)
    assert [s['key_id'] for s in both['integrity']['signatures']] == [key.key_id, other_key.key_id]
    assert {s['status'] for s in check_signatures(both, trust(key, other_key))} == {'valid'}
    resigned = seal(both, keys=[key], signed_at='2026-12-21T16:00:00Z')
    assert [s['key_id'] for s in resigned['integrity']['signatures']] == [other_key.key_id, key.key_id]
    edited = copy.deepcopy(both)
    edited['agent']['name'] = 'other-agent'
    assert 'signatures' not in seal(edited)['integrity']
    relinked = seal(both, previous='c' * 64)
    assert 'signatures' not in relinked['integrity']


def test_seal_links_to_the_previous_pack(chain):
    first, second, third = chain
    assert second['integrity']['previous_pack_sha256'] == first['integrity']['content_sha256']
    assert third['integrity']['previous_pack_sha256'] == second['integrity']['content_sha256']
    assert seal(second)['integrity']['previous_pack_sha256'] == first['integrity']['content_sha256']  # kept
    by_digest = seal(next_push(first), previous=first['integrity']['content_sha256'])
    assert by_digest['integrity']['previous_pack_sha256'] == first['integrity']['content_sha256']


def test_seal_refuses_a_wrong_previous_pack(chain):
    first = chain[0]
    other_pr = copy.deepcopy(next_push(first))
    other_pr['change']['pull_request']['number'] = 413
    with pytest.raises(SealError, match='a chain covers one pull request'):
        seal(other_pr, previous=first)
    with pytest.raises(SealError, match='not sealed'):
        seal(next_push(first), previous=unsealed())
    tampered = copy.deepcopy(first)
    tampered['agent']['name'] = 'someone-else'
    with pytest.raises(SealError, match='not a valid evidence pack'):
        seal(next_push(first), previous=tampered)
    with pytest.raises(SealError, match='created before the previous pack'):
        seal(next_push(first, created_at='2026-12-21T08:00:00Z'), previous=first)
    with pytest.raises(SealError, match='64 lowercase hex'):
        seal(next_push(first), previous='ABC')
    pack = unsealed()
    with pytest.raises(SealError, match='cannot follow itself'):
        seal(pack, previous=pack_digest(pack))
    with pytest.raises(SealError, match='previous must be'):
        seal(pack, previous=42)


def test_seal_refuses_an_invalid_pack(key):
    with pytest.raises(SealError, match='refusing to seal an invalid pack'):
        seal(unsealed(agent={}), keys=[key], previous=None)
    with pytest.raises(SealError, match='refusing to seal'):
        seal(unsealed(), keys=[key], previous=None, signed_at='yesterday')
    with pytest.raises(SealError, match='JSON object'):
        seal([], previous=None)
    with pytest.raises(SealError, match='canonicalized'):
        seal(unsealed(x_ratio=float('nan')), previous=None)


# --- verify_chain ---------------------------------------------------------------------------------------------------

def named(*packs):
    return [(f'pack-{i}.json', p) for i, p in enumerate(packs, 1)]


def test_chain_verifies_in_any_order(chain, key):
    first, second, third = chain
    report = verify_chain(named(third, first, second), trust(key))
    assert report['ok'] and report['ordered'] and report['chain_errors'] == []
    assert [e['pack_id'] for e in report['packs']] == [first['pack_id'], second['pack_id'], third['pack_id']]
    assert report['repository'] == 'github.com/example/brake-controller' and report['pull_request'] == 412
    assert verify_chain(named(first, second, third), trust(key), expect_head_commit=NEW_HEAD)['ok']


def test_tampered_pack_fails(chain, key):
    first, second, third = chain
    edited = copy.deepcopy(second)
    edited['verification'][0]['passed'] = False  # a failed test run rewritten after sealing
    report = verify_chain(named(first, edited, third), trust(key))
    assert not report['ok']
    assert any('changed after it was sealed' in e for e in report['packs'][1]['errors'])
    # Re-sealing hides the digest change but cannot carry a valid signature without the key.
    resealed = seal(edited)
    report = verify_chain(named(first, resealed, third), trust(key))
    assert not report['ok']
    assert report['packs'][1]['errors'] == ['no valid signature from a trusted key']
    assert any('do not form one chain' in e for e in report['chain_errors'])  # the next pack still points at the original


def test_signer_must_be_trusted(chain, key, other_key):
    report = verify_chain(named(*chain), trust(other_key))
    assert not report['ok']
    assert all(e['signatures'][0]['status'] == 'untrusted' for e in report['packs'])
    assert all('no valid signature from a trusted key' in e['errors'] for e in report['packs'])
    assert verify_chain(named(*chain), {}, require_signatures=False)['ok']


def test_unsupported_algorithm_is_reported_not_trusted(chain, key):
    odd = copy.deepcopy(chain[0])
    odd['integrity']['signatures'][0]['algorithm'] = 'rsa-pss'
    report = verify_chain(named(odd), trust(key))
    assert report['packs'][0]['signatures'][0]['status'] == 'unsupported' and not report['ok']


def test_chain_shape_errors(chain, key):
    first, second, third = chain
    report = verify_chain(named(first, third), trust(key))
    assert not report['ok'] and 'do not form one chain' in report['chain_errors'][0]
    fork = seal(next_push(first, 'ep-fork', '2026-12-21T14:30:00Z'), keys=[key], previous=first, signed_at=SIGNED_AT)
    report = verify_chain(named(first, second, fork), trust(key))
    assert any('forks after pack-1.json' in e for e in report['chain_errors'])
    report = verify_chain(named(first, copy.deepcopy(first)), trust(key))
    assert any('are the same pack' in e for e in report['chain_errors'])
    report = verify_chain(named(second, third), trust(key))
    assert any('that was not given' in e for e in report['chain_errors'])
    assert verify_chain(named(second, third), trust(key), allow_partial=True)['ok']
    report = verify_chain(named(first, second), trust(key), expect_head_commit='f' * 40)
    assert any('not the expected head' in e for e in report['chain_errors'])
    assert verify_chain([], trust(key))['chain_errors'] == ['no packs given']


def test_chain_must_cover_one_pull_request_in_time_order(chain, key):
    first = chain[0]
    other = next_push(first)
    other['change']['pull_request']['number'] = 413
    other = seal(other, keys=[key], previous=first['integrity']['content_sha256'], signed_at=SIGNED_AT)
    report = verify_chain(named(first, other), trust(key))
    assert any('different changes' in e for e in report['chain_errors'])
    early = seal(next_push(first, created_at='2026-12-21T08:00:00Z'), keys=[key],
                 previous=first['integrity']['content_sha256'], signed_at=SIGNED_AT)
    report = verify_chain(named(first, early), trust(key))
    assert any('was created before' in e for e in report['chain_errors'])


def test_unsealed_pack_is_an_error(chain, key):
    report = verify_chain(named(chain[0], unsealed()), trust(key))
    assert not report['ok'] and not report['ordered']
    assert 'not sealed: no integrity.content_sha256' in report['packs'][1]['errors']


# --- committed samples ----------------------------------------------------------------------------------------------

def sample_chain():
    key = SigningKey(TEST_SEED)
    first = seal(unsealed(), keys=[key], previous=None, signed_at=SIGNED_AT)
    second = seal(next_push(first), keys=[key], previous=first, signed_at=SIGNED_AT)
    return key, first, second


def test_committed_samples_regenerate_identically():
    key, first, second = sample_chain()
    assert load_pack(CHAIN / 'pr-412-push-1.json') == first
    assert load_pack(CHAIN / 'pr-412-push-2.json') == second
    assert json.loads((CHAIN / 'sample-signer.pub.jwk').read_text()) == key.public_jwk()
    assert trusted_keys([CHAIN / 'sample-signer.pub.jwk']) == {key.key_id: key.public}


def test_samples_verify_with_the_bundled_validator_alone():
    packs = [(p.name, load_pack(p)) for p in sorted(CHAIN.glob('pr-412-*.json'))]
    report = verify_chain(packs, trusted_keys([CHAIN / 'sample-signer.pub.jwk']))
    assert report['ok'], report


# --- CLI ------------------------------------------------------------------------------------------------------------

def test_cli_round_trip(tmp_path, capsys):
    assert seal_cli(['keygen', '-o', str(tmp_path / 'ci.jwk')]) == 0
    kid = capsys.readouterr().out.strip()
    assert kid.startswith('ed25519:')
    src = tmp_path / 'p.json'
    src.write_text(json.dumps(unsealed()))
    assert seal_cli(['seal', str(src), '--first', '--key', str(tmp_path / 'ci.jwk'), '-o', str(tmp_path / '1.json')]) == 0
    assert 'previous: none (first pack)' in capsys.readouterr().err
    (tmp_path / 'n.json').write_text(json.dumps(next_push(load_pack(tmp_path / '1.json'))))
    assert seal_cli(['seal', str(tmp_path / 'n.json'), '--previous', str(tmp_path / '1.json'),
                     '--key', str(tmp_path / 'ci.jwk'), '-o', str(tmp_path / '2.json')]) == 0
    capsys.readouterr()
    args = ['verify-chain', str(tmp_path / '2.json'), str(tmp_path / '1.json'), '--public-key', str(tmp_path / 'ci.pub.jwk')]
    assert seal_cli(args) == 0
    out = capsys.readouterr().out
    assert 'chain of 2 pack(s) for github.com/example/brake-controller pull request #412: OK' in out
    assert out.index('1.json') < out.index('2.json')
    assert seal_cli(args + ['--format', 'json', '--expect-head-commit', NEW_HEAD]) == 0
    assert json.loads(capsys.readouterr().out)['ok'] is True
    assert seal_cli(['verify-chain', str(tmp_path / '2.json'), '--public-key', str(tmp_path / 'ci.pub.jwk')]) == 1
    assert 'chain error' in capsys.readouterr().out


def test_cli_seal_to_stdout_and_unsigned(tmp_path, capsys):
    src = tmp_path / 'p.json'
    src.write_text(json.dumps(unsealed()))
    assert seal_cli(['seal', str(src)]) == 2
    assert '--unsigned' in capsys.readouterr().err
    assert seal_cli(['seal', str(src), '--unsigned']) == 0
    sealed = json.loads(capsys.readouterr().out)
    assert 'signatures' not in sealed['integrity'] and validate_pack(sealed) == []


def test_cli_warns_about_a_readable_private_key(tmp_path, capsys):
    if os.name != 'posix':
        pytest.skip('POSIX permissions')
    write_keypair(tmp_path / 'k.jwk')
    os.chmod(tmp_path / 'k.jwk', 0o644)
    src = tmp_path / 'p.json'
    src.write_text(json.dumps(unsealed()))
    assert seal_cli(['seal', str(src), '--first', '--key', str(tmp_path / 'k.jwk'), '-o', str(tmp_path / 'o.json')]) == 0
    assert 'can be read by other users' in capsys.readouterr().err


def test_cli_usage_errors(tmp_path, capsys):
    assert seal_cli(['verify-chain', str(CHAIN / 'pr-412-push-1.json')]) == 2
    assert '--no-signatures' in capsys.readouterr().err
    assert seal_cli(['verify-chain', str(CHAIN / 'pr-412-push-1.json'), '--no-signatures']) == 0
    capsys.readouterr()
    assert seal_cli(['verify-chain', str(tmp_path / 'missing.json'), '--no-signatures']) == 2
    assert seal_cli(['seal', str(tmp_path / 'missing.json'), '--unsigned']) == 2
    assert seal_cli(['seal', str(CHAIN / 'pr-412-push-2.json'), '--unsigned', '--previous-sha256', 'nope']) == 2
    assert seal_cli(['keygen', '-o', str(tmp_path / 'k.jwk'), '--public-output', str(tmp_path / 'k.jwk')]) == 2
    assert 'must differ' in capsys.readouterr().err
    with pytest.raises(SystemExit):
        seal_cli(['seal', 'p.json', '--first', '--previous', 'q.json'])
