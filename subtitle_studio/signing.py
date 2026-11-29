"""Minimal HMAC signing used to model issuing authority.

The publishing desk holds a private key.  The channel controller is configured
with the desk's key as its only trusted authority, so a signer that merely
*knows the command name* (for example a font-package supplier) cannot produce a
packet the controller will accept.  Signatures are computed over the canonical
semantic encoding already used for content hashes.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import hmac

from .canonical import canonical_bytes


@dataclass(frozen=True)
class Signer:
    role: str
    key: bytes

    def sign(self, payload: dict) -> str:
        return hmac.new(self.key, canonical_bytes(payload), hashlib.sha256).hexdigest()

    def verify(self, payload: dict, signature: str | None) -> bool:
        if not signature:
            return False
        return hmac.compare_digest(self.sign(payload), signature)

    @property
    def fingerprint(self) -> str:
        return hashlib.sha256(self.key).hexdigest()[:16]
