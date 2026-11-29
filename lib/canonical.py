"""Canonical JSON serialization used for signing and fingerprinting.

The whole point of the offline exchange is that a *versioned* packet is the
transferable unit.  Signatures must cover exactly the bytes another party will
re-canonicalize, so every producer/consumer goes through this one helper.
"""

from __future__ import annotations

import hashlib
import json


def dumps(obj) -> bytes:
    """Deterministic, compact, UTF-8 JSON bytes (key order independent)."""
    return json.dumps(
        obj,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


def sha256_hex(obj_or_bytes) -> str:
    data = obj_or_bytes if isinstance(obj_or_bytes, (bytes, bytearray)) else dumps(obj_or_bytes)
    return hashlib.sha256(data).hexdigest()
