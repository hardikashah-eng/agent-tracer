"""Ed25519 signatures (RFC 8032) with no required dependency.

Verification always works: it uses only the standard library, so a reviewer can check a signed
evidence pack with nothing but Python installed. Signing prefers the ``cryptography`` package when
it is importable, because OpenSSL's signer runs in constant time; otherwise it falls back to the
pure-Python code below, which is correct but not hardened against timing side channels. That is an
acceptable risk for a short-lived CI runner or a developer laptop signing a few packs, not for a
shared signing service (see docs/EVIDENCE_SIGNING.md).

    seed = os.urandom(32)
    pub = public_key(seed)
    sig = sign(seed, b'message')
    verify(pub, b'message', sig)  # True
"""
from __future__ import annotations

import hashlib

_P = 2 ** 255 - 19
_L = 2 ** 252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_IDENTITY = (0, 1, 1, 0)


def _sha512_int(*parts: bytes) -> int:
    return int.from_bytes(hashlib.sha512(b''.join(parts)).digest(), 'little')


def _add(p, q):
    """Point addition in extended twisted Edwards coordinates (RFC 8032, 5.1.4)."""
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _P
    b = (y1 + x1) * (y2 + x2) % _P
    c = 2 * t1 * t2 * _D % _P
    d = 2 * z1 * z2 % _P
    e, f, g, h = b - a, d - c, d + c, b + a
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(scalar: int, point):
    result = _IDENTITY
    while scalar > 0:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _equal(p, q) -> bool:
    return (p[0] * q[2] - q[0] * p[2]) % _P == 0 and (p[1] * q[2] - q[1] * p[2]) % _P == 0


def _recover_x(y: int, sign: int):
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_BASE = (_GX, _GY, 1, _GX * _GY % _P)


def _compress(point) -> bytes:
    zinv = pow(point[2], _P - 2, _P)
    x, y = point[0] * zinv % _P, point[1] * zinv % _P
    return (y | ((x & 1) << 255)).to_bytes(32, 'little')


def _decompress(data: bytes):
    if len(data) != 32:
        return None
    y = int.from_bytes(data, 'little')
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)  # also refuses y >= p, so every accepted encoding is canonical
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def _expand(seed: bytes):
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError('an Ed25519 private key is a 32-byte seed')
    digest = hashlib.sha512(bytes(seed)).digest()
    scalar = int.from_bytes(digest[:32], 'little')
    scalar &= (1 << 254) - 8
    scalar |= 1 << 254
    return scalar, digest[32:]


def _cryptography_key(seed: bytes):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    except ImportError:  # optional: the pure-Python signer below is the fallback
        return None
    return Ed25519PrivateKey.from_private_bytes(bytes(seed))


def backend() -> str:
    """Which signer ``sign`` uses: ``cryptography`` (constant time) or ``pure-python``."""
    try:
        import cryptography.hazmat.primitives.asymmetric.ed25519  # noqa: F401
    except ImportError:
        return 'pure-python'
    return 'cryptography'


def public_key(seed: bytes) -> bytes:
    scalar, _ = _expand(seed)
    return _compress(_mul(scalar, _BASE))


def sign_pure(seed: bytes, message: bytes) -> bytes:
    """RFC 8032 signing in pure Python. Deterministic; not constant time."""
    scalar, prefix = _expand(seed)
    pub = _compress(_mul(scalar, _BASE))
    r = _sha512_int(prefix, message) % _L
    big_r = _compress(_mul(r, _BASE))
    k = _sha512_int(big_r, pub, message) % _L
    s = (r + k * scalar) % _L
    return big_r + s.to_bytes(32, 'little')


def sign(seed: bytes, message: bytes) -> bytes:
    """Sign with ``cryptography`` when installed, else in pure Python. Both give identical bytes."""
    _expand(seed)  # same error for a bad seed on both paths
    key = _cryptography_key(seed)
    if key is not None:
        return key.sign(bytes(message))
    return sign_pure(seed, message)


def verify(pub: bytes, message: bytes, signature: bytes) -> bool:
    """Strict RFC 8032 verification: canonical encodings only, S < L, [S]B == R + [k]A."""
    if not isinstance(pub, (bytes, bytearray)) or not isinstance(signature, (bytes, bytearray)):
        return False
    if len(pub) != 32 or len(signature) != 64:
        return False
    point_a = _decompress(bytes(pub))
    point_r = _decompress(bytes(signature[:32]))
    if point_a is None or point_r is None:
        return False
    s = int.from_bytes(signature[32:], 'little')
    if s >= _L:
        return False
    k = _sha512_int(bytes(signature[:32]), bytes(pub), bytes(message)) % _L
    return _equal(_mul(s, _BASE), _add(point_r, _mul(k, point_a)))
