"""Semantic Versioning 2.0.0, strict: no leading "v", no leading zeros. Mirrors semver.ts."""
import re

_SEMVER = re.compile(
    r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)"
    r"(?:-((?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*)(?:\.(?:0|[1-9]\d*|\d*[a-zA-Z-][0-9a-zA-Z-]*))*))?"
    r"(?:\+([0-9a-zA-Z-]+(?:\.[0-9a-zA-Z-]+)*))?",
    re.ASCII,
)


def is_semver(v: object) -> bool:
    return isinstance(v, str) and len(v) <= 64 and _SEMVER.fullmatch(v) is not None


def compare_semver(a: str, b: str) -> int:
    """Precedence per semver.org section 11 (build metadata ignored): -1, 0 or 1."""
    pa, pb = _SEMVER.fullmatch(a), _SEMVER.fullmatch(b)
    if not pa or not pb:
        raise ValueError("not a semantic version")
    for i in (1, 2, 3):
        d = int(pa[i]) - int(pb[i])
        if d:
            return -1 if d < 0 else 1
    ra, rb = pa[4], pb[4]
    if ra is None and rb is None:
        return 0
    if ra is None:
        return 1
    if rb is None:
        return -1
    xa, xb = ra.split("."), rb.split(".")
    for i in range(max(len(xa), len(xb))):
        if i >= len(xa):
            return -1
        if i >= len(xb):
            return 1
        ia, ib = xa[i], xb[i]
        na, nb = ia.isascii() and ia.isdigit(), ib.isascii() and ib.isdigit()
        if na and nb:
            d = int(ia) - int(ib)
            if d:
                return -1 if d < 0 else 1
        elif na:
            return -1
        elif nb:
            return 1
        elif ia != ib:
            return -1 if ia < ib else 1
    return 0
