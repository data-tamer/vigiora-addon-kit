"""A Go-style duration ("30s", "1m30s") in nanoseconds; only text, and not past what a 64-bit count of nanoseconds holds."""
from __future__ import annotations

import re
from typing import Any

_DURATION = re.compile(r"([0-9]+(\.[0-9]+)?(h|m|s|ms|us|ns))+")
_DURATION_TERM = re.compile(r"([0-9]+(?:\.[0-9]+)?)(ms|us|ns|h|m|s)")
_DURATION_UNIT_NS = {"h": 3600e9, "m": 60e9, "s": 1e9, "ms": 1e6, "us": 1e3, "ns": 1.0}


def parse_duration(v: Any) -> float | None:
    if not isinstance(v, str):
        return None
    t = v.strip()
    if not _DURATION.fullmatch(t):
        return None
    total = 0.0
    for m in _DURATION_TERM.finditer(t):
        total += float(m.group(1)) * _DURATION_UNIT_NS[m.group(2)]
    return None if total > 9223372036854775807 else total
