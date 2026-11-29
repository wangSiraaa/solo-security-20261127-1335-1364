"""Envelope construction and terminal-side opening.

Each notice is split into two artefacts:

  envelope   Travels through any external gateway.  It carries only routing,
             timing, a one-time *public wake marker* (only when the notice's
             public-copy consent is granted), and an *opaque sealed blob*.
             It never carries the personal line, the room, or a plaintext
             level.  It is signed by the dispatcher and bound to a device
             generation.

  sealed blob
             RSA-OAEP encrypted to a specific device *generation*'s public key.
             Contains the urgency level and (for a trusted terminal only) the
             personal line.  An old public screen cannot open it while locked;
             a trusted terminal can unseal it inside the lock-screen process.

`envelope_exposes()` exists so tests can prove that no envelope the gateway
sees contains a forbidden identity/room/level field.
"""

from __future__ import annotations

import json

from . import crypto
from .canonical import dumps, sha256_hex
from .model import GATEWAY_FORBIDDEN_KEYS


def sealed_payload(notice: dict) -> dict:
    """Plaintext placed *inside* the seal.

    Only routing/timing + the confidential urgency level.  The personal line
    (name/room) is NOT here: `view_contract.known_only_by_terminals` says
    terminals already hold it locally, so it is never transmitted - not even
    sealed - and definitely never enters the gateway-visible envelope.
    """
    return {
        "notice": notice["notice"],
        "version": notice["version"],
        "level": notice["level"],
        "target": notice["target"],
        "tick": notice["tick"],
        "until": notice["until"],
        "generation": notice["generation"],
    }


def build_envelope(
    notice: dict,
    device_name: str,
    device_public_key: str,
    *,
    dispatcher_private_key: str,
) -> dict:
    """Produce the gateway-visible envelope for one notice -> one device."""
    payload_bytes = dumps(sealed_payload(notice))
    sealed = crypto.seal(device_public_key, payload_bytes)

    envelope = {
        "envelope_version": 1,
        "notice": notice["notice"],
        "version": notice["version"],
        "destination": device_name,
        "generation": notice["generation"],
        "tick": notice["tick"],
        "until": notice["until"],
        "seal_sha256": sha256_hex(sealed),
        "sealed_payload": sealed.hex(),
        # Public single-purpose wake marker: PRESENT only with consent.
        "public_wake": "urgent" if notice.get("publish_level") is True else None,
    }
    _assert_clean(envelope)
    envelope["dispatch_sig"] = crypto.sign_obj(dispatcher_private_key, envelope)
    return envelope


def _assert_clean(envelope: dict) -> None:
    bad = envelope_exposes(envelope)
    if bad:
        raise ValueError(f"envelope would expose forbidden fields: {sorted(bad)}")


def envelope_exposes(visible: dict) -> set:
    """Forbidden keys reachable in a gateway-visible structure (for asserts)."""
    found = set()
    stack = [visible]
    while stack:
        cur = stack.pop()
        if isinstance(cur, dict):
            for k, v in cur.items():
                if k in GATEWAY_FORBIDDEN_KEYS:
                    found.add(k)
                stack.append(v)
        elif isinstance(cur, list):
            stack.extend(cur)
    return found


def verify_envelope(dispatcher_public_key: str, envelope: dict) -> bool:
    body = {k: v for k, v in envelope.items() if k != "dispatch_sig"}
    return crypto.verify_obj(dispatcher_public_key, body, envelope["dispatch_sig"])


def unseal_payload(device_private_key: str, envelope: dict) -> dict:
    return json.loads(crypto.unseal(device_private_key, bytes.fromhex(envelope["sealed_payload"])))
