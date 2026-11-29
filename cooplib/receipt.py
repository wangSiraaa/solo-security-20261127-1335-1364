"""The physical acceptance receipt a contributor holds.

A receipt is a *plain-text* signed envelope so it can be printed, handed over,
and later read back by a stranger.  Format::

    ARCHIVE-COOP-RECEIPT/1
    key_id: <issuing receiving-station key id>
    data: <canonical-JSON of the receipt payload>
    signature_b64: <base64 Ed25519 signature over the canonical data bytes>

The signature covers exactly the same canonical bytes the JSON envelopes use,
so one code path verifies both.  The payload contains:

* ``receipt_key``  -- opaque 32-hex lookup key, equal to the entry's leaf key.
  It is a random per-application nonce, so two applications for the same
  person/title never share a key, and a reader holding only their own receipt
  cannot enumerate or correlate anyone else's.
* ``return_no`` and ``period_label`` -- non-secret data printed on the slip so
  a contributor can be routed to the right register.
* ``digest`` -- SHA-256 of the delivered oral-transcript manuscript.

The authoritative decision that combines a genuine receipt with one register's
seal lives in ``cooplib.register.decide`` (and is re-implemented standalone in
``deliverables/verify_register.py``); this module only encodes/decodes.
"""
from __future__ import annotations

import json
from typing import Any

RECEIPT_SCHEMA = "archive-coop-receipt/1"


def receipt_data(*, receipt_key: str, return_no: str, period_label: str,
                 digest: str, manuscript_id: str, edition: str,
                 issued_at: str, issuer_key: str) -> dict[str, Any]:
    return {
        "type": "acceptance-receipt",
        "receipt_key": receipt_key,
        "return_no": return_no,
        "period_label": period_label,
        "manuscript_id": manuscript_id,
        "edition": edition,
        "hash_algorithm": "sha-256",
        "digest": digest,
        "issued_at": issued_at,
        "issuer": issuer_key,
    }


def render_receipt(data: dict[str, Any], key_id: str, signature_b64: str) -> str:
    body = json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return (
        f"{RECEIPT_SCHEMA}\n"
        f"key_id: {key_id}\n"
        f"data: {body}\n"
        f"signature_b64: {signature_b64}\n"
    )


def parse_receipt(text: str) -> dict[str, Any]:
    """Return {'schema','key_id','data','signature_b64'} or raise ValueError."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != RECEIPT_SCHEMA:
        raise ValueError("not a receipt file (bad header)")
    fields: dict[str, str] = {}
    for line in lines[1:]:
        if not line.strip():
            continue
        if ":" not in line:
            raise ValueError(f"malformed receipt line: {line!r}")
        name, _, value = line.partition(":")
        fields[name.strip()] = value.strip()
    for required in ("key_id", "data", "signature_b64"):
        if required not in fields:
            raise ValueError(f"receipt missing field {required!r}")
    data = json.loads(fields["data"])
    if not isinstance(data, dict):
        raise ValueError("receipt data is not a JSON object")
    return {
        "schema": RECEIPT_SCHEMA,
        "key_id": fields["key_id"],
        "data": data,
        "signature_b64": fields["signature_b64"],
    }
