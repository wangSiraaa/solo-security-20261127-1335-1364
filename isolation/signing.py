"""Institution signing / verification.

Records (demands, workstation commitments, quotas) are only trusted if they
carry a valid HMAC-SHA256 tag made with an *institution* key.  The outsourcing
supplier never holds this key, so it cannot forge or alter demands or
commitments — it may only propose scheduling suggestions (which are ignored for
decisions and certificates).

This is a symmetric scheme: the institution's verification station holds the
same secret.  That is enough for the in-house trust boundary modelled here
("馆内验签").  For a public-key variant, swap ``_tag`` for an Ed25519 signature;
the rest of the system only depends on this module's interface.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
from dataclasses import dataclass
from typing import Any, Dict, Mapping


ALG = "HMAC-SHA256"


class SignatureError(Exception):
    """Raised when a record is unsigned, malformed, or tampered with."""


@dataclass(frozen=True)
class Key:
    """An institution signing key (secret bytes + a public label)."""

    secret: bytes
    key_id: str = "inst"

    def __post_init__(self) -> None:
        if not isinstance(self.secret, (bytes, bytearray)) or len(self.secret) < 16:
            raise ValueError("signing secret must be at least 16 bytes")

    @classmethod
    def generate(cls, key_id: str = "inst") -> "Key":
        return cls(secret=os.urandom(32), key_id=key_id)


def new_key(key_id: str = "inst") -> Key:
    return Key.generate(key_id)


class KeyRing:
    """Maps ``key_id -> Key`` so old records survive a shift/key rotation.

    "换班后重新核证" — after a shift change the verifier may hold several
    institution keys; verification picks the one named by the envelope.
    """

    def __init__(self, keys: Mapping[str, Key] | None = None) -> None:
        self._keys: Dict[str, Key] = dict(keys or {})

    def add(self, key: Key) -> None:
        self._keys[key.key_id] = key

    def get(self, key_id: str) -> Key:
        try:
            return self._keys[key_id]
        except KeyError as exc:  # pragma: no cover - message only
            raise SignatureError(f"unknown key_id {key_id!r}") from exc

    def __contains__(self, key_id: object) -> bool:
        return key_id in self._keys


def canonical(payload: Any) -> bytes:
    """Deterministic byte encoding used for both signing and verification."""
    return json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")


def _tag(payload: Any, key: Key) -> str:
    return hmac.new(key.secret, canonical(payload), hashlib.sha256).hexdigest()


def sign_payload(payload: Mapping[str, Any], key: Key) -> Dict[str, Any]:
    """Wrap ``payload`` in a signed envelope."""
    body = dict(payload)
    return {"alg": ALG, "key_id": key.key_id, "payload": body, "sig": _tag(body, key)}


def verify_payload(envelope: Mapping[str, Any], key: Key) -> Dict[str, Any]:
    """Return the payload if the envelope verifies, else raise ``SignatureError``."""
    if not isinstance(envelope, Mapping):
        raise SignatureError("record is not a mapping")
    if envelope.get("alg") != ALG:
        raise SignatureError("unexpected signature algorithm")
    if "payload" not in envelope or "sig" not in envelope:
        raise SignatureError("record is not signed")
    payload = envelope["payload"]
    if not isinstance(payload, Mapping):
        raise SignatureError("payload must be a mapping")
    expected = _tag(payload, key)
    if not hmac.compare_digest(expected, str(envelope["sig"])):
        raise SignatureError("signature does not verify")
    return dict(payload)


def sign_record(record: Any, key: Key) -> Dict[str, Any]:
    """Sign an object exposing ``to_payload()`` (or a plain mapping)."""
    payload = record.to_payload() if hasattr(record, "to_payload") else dict(record)
    return sign_payload(payload, key)


def verify_record(envelope: Mapping[str, Any], key: Key | KeyRing) -> Dict[str, Any]:
    """Verify an envelope against a single key or a key ring."""
    if isinstance(key, KeyRing):
        key_id = envelope.get("key_id") if isinstance(envelope, Mapping) else None
        if key_id not in key:
            raise SignatureError(f"unknown key_id {key_id!r}")
        key = key.get(key_id)  # type: ignore[assignment]
    if isinstance(envelope, Mapping) and envelope.get("key_id") != key.key_id:
        raise SignatureError("key_id mismatch")
    return verify_payload(envelope, key)
