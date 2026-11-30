"""Canonical, Fraction-aware encoding and HMAC tokens (stdlib only).

The tolerance subsystem must never lose precision, so rational numbers travel
as explicit ``{"num": ..., "den": ...}`` fractions inside the canonical JSON
form -- never as binary floats, never as rounded decimals.  Tokens are
HMAC-SHA256 over that canonical form, reusing the same primitive as the rest
of the station but kept in a dedicated codec so exact-rational payloads have
one unambiguous serialisation.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from fractions import Fraction
from typing import Any, Tuple

TAG = "tol-credential-v1"


class Unserializable(TypeError):
    """Raised when a payload cannot be represented canonically."""


def _simplify(obj: Any) -> Any:
    if isinstance(obj, Fraction):
        if obj.denominator <= 0:
            raise Unserializable("fraction denominator must be positive")
        return {"num": obj.numerator, "den": obj.denominator}
    if isinstance(obj, dict):
        return {str(k): _simplify(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_simplify(v) for v in obj]
    if isinstance(obj, (str, int, bool)) or obj is None:
        return obj
    raise Unserializable(f"no exact canonical form for {type(obj)!r}")


def canon(obj: Any) -> bytes:
    """Deterministic canonical bytes; Fractions keep full precision."""
    return json.dumps(
        _simplify(obj), sort_keys=True, separators=(",", ":"), ensure_ascii=True
    ).encode()


def sign(key: bytes, payload: dict, key_id: str) -> dict:
    """Wrap ``payload`` in a tagged, HMAC-signed token envelope."""
    body = {"key_id": key_id, "tag": TAG, "payload": payload}
    body["sig"] = hmac.new(key, canon(body), hashlib.sha256).hexdigest()
    return body


def _unsigned(token: dict) -> dict:
    return {k: v for k, v in token.items() if k != "sig"}


def verify(key: bytes, token: dict) -> bool:
    """Constant-time signature check over the exact canonical bytes."""
    if not isinstance(token, dict) or token.get("tag") != TAG or "sig" in _unsigned(token):
        return False
    expected = hmac.new(key, canon(_unsigned(token)), hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, token.get("sig", ""))


def payload_of(token: dict) -> dict:
    """Return the signed payload (call :func:`verify` first)."""
    return token["payload"]


def key_fingerprint(key: bytes) -> str:
    """Public, non-secret id for a signing key."""
    return hashlib.sha256(key).hexdigest()[:16]


def as_fraction(obj: Any) -> Fraction:
    """Read a ``{"num", "den"}`` exact fraction back into a :class:`Fraction`."""
    if isinstance(obj, Fraction):
        return obj
    if isinstance(obj, dict) and set(obj) == {"num", "den"}:
        return Fraction(obj["num"], obj["den"])
    raise Unserializable(f"not an exact fraction: {obj!r}")


def split_fraction(value: Fraction) -> Tuple[int, int]:
    return value.numerator, value.denominator
