"""Release signing: pure Python ed25519 (RFC 8032) and a content digest of an unpacked release.

Standard library only, no new dependency. Slow compared with a C library (a verify takes well under a
second), which is fine for one check per update. The secret seed never ships with the app: only
verify() and manifest_digest() run on friends' PCs; public_key() and sign() are for tools/sign_release.py.

Library module: every value is an argument.
"""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

RELEASE_MESSAGE_PREFIX = b"aar-release-v1\n"
_RELEASE_VERSION = re.compile(r"\d+\.\d+\.\d+")

# Curve constants, RFC 8032 section 5.1.
_P = 2 ** 255 - 19
_D = (-121665 * pow(121666, _P - 2, _P)) % _P
_Q = 2 ** 252 + 27742317777372353535851937790883648493       # group order L
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)


def _sha512(data: bytes) -> bytes:
    return hashlib.sha512(data).digest()


def _sha512_mod_q(data: bytes) -> int:
    return int.from_bytes(_sha512(data), "little") % _Q


# Points in extended homogeneous coordinates (X, Y, Z, T), x = X/Z, y = Y/Z, x*y = T/Z.

def _add(a, b):
    A = (a[1] - a[0]) * (b[1] - b[0]) % _P
    B = (a[1] + a[0]) * (b[1] + b[0]) % _P
    C = 2 * a[3] * b[3] * _D % _P
    D = 2 * a[2] * b[2] % _P
    E, F, G, H = B - A, D - C, D + C, B + A
    return (E * F % _P, G * H % _P, F * G % _P, E * H % _P)


def _mul(s: int, p):
    q = (0, 1, 1, 0)        # neutral element
    while s > 0:
        if s & 1:
            q = _add(q, p)
        p = _add(p, p)
        s >>= 1
    return q


def _equal(a, b) -> bool:
    if (a[0] * b[2] - b[0] * a[2]) % _P != 0:
        return False
    return (a[1] * b[2] - b[1] * a[2]) % _P == 0


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P != 0:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P != 0:
        return None
    if (x & 1) != sign:
        x = _P - x
    return x


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0)
_G = (_GX, _GY, 1, _GX * _GY % _P)


def _compress(p) -> bytes:
    zinv = pow(p[2], _P - 2, _P)
    x, y = p[0] * zinv % _P, p[1] * zinv % _P
    return int.to_bytes(y | ((x & 1) << 255), 32, "little")


def _decompress(s: bytes):
    if len(s) != 32:
        return None
    y = int.from_bytes(s, "little")
    sign = y >> 255
    y &= (1 << 255) - 1
    x = _recover_x(y, sign)
    if x is None:
        return None
    return (x, y, 1, x * y % _P)


def valid_public_key(pub: bytes) -> bool:
    """True when pub decodes to a curve point that is not of small order (8 * A is not the neutral
    element). A small order key would accept signatures nobody made with a real secret. Never raises."""
    try:
        a = _decompress(bytes(pub)) if isinstance(pub, (bytes, bytearray)) else None
        return a is not None and not _equal(_mul(8, a), (0, 1, 1, 0))
    except Exception:
        return False


def _expand(seed: bytes) -> tuple[int, bytes]:
    if not isinstance(seed, (bytes, bytearray)) or len(seed) != 32:
        raise ValueError("ed25519 seed must be 32 bytes")
    h = _sha512(bytes(seed))
    a = int.from_bytes(h[:32], "little")
    a &= (1 << 254) - 8
    a |= 1 << 254
    return a, h[32:]


def public_key(seed: bytes) -> bytes:
    """The 32 byte public key for a 32 byte secret seed."""
    a, _ = _expand(seed)
    return _compress(_mul(a, _G))


def sign(seed: bytes, msg: bytes) -> bytes:
    """The 64 byte ed25519 signature of msg."""
    a, prefix = _expand(seed)
    pub = _compress(_mul(a, _G))
    r = _sha512_mod_q(prefix + msg)
    big_r = _compress(_mul(r, _G))
    h = _sha512_mod_q(big_r + pub + msg)
    s = (r + h * a) % _Q
    return big_r + int.to_bytes(s, 32, "little")


def verify(pub: bytes, msg: bytes, sig: bytes) -> bool:
    """True only for a valid signature. Never raises: any bad input gives False."""
    try:
        if not all(isinstance(v, (bytes, bytearray)) for v in (pub, msg, sig)):
            return False
        pub, msg, sig = bytes(pub), bytes(msg), bytes(sig)
        if len(pub) != 32 or len(sig) != 64:
            return False
        a = _decompress(pub)
        r = _decompress(sig[:32])
        if a is None or r is None:
            return False
        s = int.from_bytes(sig[32:], "little")
        if s >= _Q:
            return False
        h = _sha512_mod_q(sig[:32] + pub + msg)
        return _equal(_mul(s, _G), _add(r, _mul(h, a)))
    except Exception:
        return False


def release_message(version: str, required: bool, digest: bytes) -> bytes:
    """The bytes a release signature covers:
    b"aar-release-v1\\n" + version (ASCII X.Y.Z) + b"\\n" + (b"1" required, b"0" not) + b"\\n" + 32 byte digest.
    Raises ValueError for a version that is not X.Y.Z or a digest that is not 32 bytes."""
    if not isinstance(version, str) or not _RELEASE_VERSION.fullmatch(version):
        raise ValueError(f"release version must be X.Y.Z, got {version!r}")
    if not isinstance(digest, (bytes, bytearray)) or len(digest) != 32:
        raise ValueError("release digest must be 32 bytes")
    return (RELEASE_MESSAGE_PREFIX + version.encode("ascii") + b"\n" + (b"1" if required else b"0") + b"\n"
            + bytes(digest))


def manifest_digest(root: Path) -> bytes:
    """sha256 over every file under root, in sorted relative POSIX path order, of
    path + NUL + sha256(file bytes) + newline. Folders on their own do not count."""
    root = Path(root)
    files = sorted((p.relative_to(root).as_posix(), p) for p in root.rglob("*") if p.is_file())
    outer = hashlib.sha256()
    for rel, path in files:
        inner = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                inner.update(chunk)
        outer.update(rel.encode("utf-8") + b"\0" + inner.digest() + b"\n")
    return outer.digest()
