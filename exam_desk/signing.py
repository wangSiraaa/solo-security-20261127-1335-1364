"""Minimal tamper-evident signing for synthetic credentials.

This is *not* production cryptography — it is an HMAC with a demo key, present
only so that the "independently verifiable" claim chits in the single-use
product can be checked for tampering in tests and in the walkthrough.
"""
from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, Mapping

# Demo key.  A real deployment would use asymmetric keys with the private half
# held only by the issuing desk.
_DEMO_KEY = b"synthetic-arrangement-demo-key/not-for-production"


def _canonical(payload: Mapping[str, Any]) -> bytes:
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def sign(payload: Mapping[str, Any]) -> str:
    return hmac.new(_DEMO_KEY, _canonical(payload), hashlib.sha256).hexdigest()


def check(payload: Mapping[str, Any], signature: str) -> bool:
    if not signature:
        return False
    return hmac.compare_digest(sign(payload), signature)


# --------------------------------------------------------------------------- #
# Canonical payloads (must stay in sync with model field names)
# --------------------------------------------------------------------------- #
def anchor_payload(exam: str, room: str, alias: str) -> dict[str, Any]:
    return {"kind": "session_anchor", "exam": exam, "room": room, "alias": alias}


def receipt_payload(exam: str, room: str, receipt_id: str) -> dict[str, Any]:
    """Canonical payload for an anonymous submission receipt.

    It deliberately carries no alias: the receipt is an opaque per-session
    token that the candidate keeps after leaving.
    """
    return {
        "kind": "submission_receipt",
        "exam": exam,
        "room": room,
        "receipt_id": receipt_id,
    }


def claim_payload(
    exam: str, room: str, alias: str, right: str, reader: str, item: str
) -> dict[str, Any]:
    return {
        "kind": "single_use",
        "exam": exam,
        "room": room,
        "alias": alias,
        "right": right,
        "reader": reader,
        "item": item,
    }
