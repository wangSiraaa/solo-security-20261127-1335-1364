"""Content-bound merge receipts and the production-side merge ledger.

The dispatcher's question — "was that round a rehearsal or already on air?" —
is answered by keeping three *distinct* facts apart:

* ``trial``   — a sandbox/rehearsal merge of an incoming packet;
* ``commit``  — the public text was really written into the shared draft;
* ``confirm`` — the counterparty acknowledged the commit.

A **merge receipt** exists only for a ``commit`` fact.  It is bound to the
*content* that was committed (packet fingerprint + committed-document hash),
not merely to a packet number.  Two old clients that reuse the same
``PKT-...`` number for different payloads therefore get different receipts,
and one client's receipt can never be used to claim the other client's draft
has "entered the version".

Receipts contain only allowlisted public span data; private notes, internal
``MX-``/``PV-`` ids and full-text offsets never enter them.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

from .document import document_hash
from .privacy import _location_view

RECEIPT_SCHEMA = "collab-merge-receipt/v1"
LEDGER_SCHEMA = "collab-production-merge-ledger/v1"
TRIAL_SCHEMA = "collab-merge-trial/v1"


def _short_hash(payload: Any) -> str:
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return "sha256:" + hashlib.sha256(blob).hexdigest()[:16]


def packet_fingerprint(packet: Dict[str, Any]) -> str:
    """Content fingerprint of a public packet.

    Deliberately ignores ``packet_id``: two packets that merely share a
    self-assigned number are *not* the same order.  The fingerprint covers the
    author, the declared result document and each change's public span, so a
    near-identical third-party packet hashes differently.
    """
    changes = packet.get("changes", [])
    span_view = [
        {
            "id": c.get("id"),
            "kind": c.get("kind"),
            "anchor": c.get("anchor"),
            "start": c.get("start"),
            "end": c.get("end"),
            "removed": c.get("removed"),
            "inserted": c.get("inserted"),
        }
        for c in changes
    ]
    return _short_hash(
        {
            "author": packet.get("author"),
            "doc": (packet.get("doc") or {}).get("anchors"),
            "changes": span_view,
        }
    )


def reservation_id(packet: Dict[str, Any]) -> str:
    """Pre-identifiable reservation handle.

    Both sides can compute this from the packet before any commit happens.  The
    reservation itself has *no issuance effect*: it only names the order.
    """
    return "RSV-" + packet_fingerprint(packet).split(":", 1)[1]


def receipt_id_for(fingerprint: str, committed_doc_hash: str) -> str:
    """Deterministic receipt id: same order + same result => same receipt."""
    digest = hashlib.sha256(f"{fingerprint}|{committed_doc_hash}".encode()).hexdigest()[:16]
    return "RCPT-" + digest


def build_receipt(
    *,
    packet: Dict[str, Any],
    committed_doc: Dict[str, Any],
    merge_op_id: str,
    affected_locations: List[Dict[str, Any]],
    workspace: str,
    committed_at: str,
) -> Dict[str, Any]:
    fingerprint = packet_fingerprint(packet)
    committed_hash = document_hash(committed_doc)
    return {
        "schema": RECEIPT_SCHEMA,
        "kind": "commit",
        "issuable": True,
        "receipt_id": receipt_id_for(fingerprint, committed_hash),
        "source_packet_id": packet.get("packet_id"),
        "source_packet_fingerprint": fingerprint,
        "source_author": packet.get("author"),
        "base_hash": document_hash(packet.get("base_doc") or {}),
        "committed_doc_hash": committed_hash,
        "merge_op_id": merge_op_id,
        "affected_locations": [_location_view(loc) for loc in affected_locations],
        "affected_count": len(affected_locations),
        "workspace": workspace,
        "committed_at": committed_at,
    }


def build_trial(
    *,
    packet: Dict[str, Any],
    would_be_doc: Optional[Dict[str, Any]],
    affected_locations: List[Dict[str, Any]],
    conflicts: List[Dict[str, Any]],
    workspace: str,
    trialed_at: str,
) -> Dict[str, Any]:
    """A rehearsal token.  Explicitly *not issuable*: no receipt, no effect."""
    return {
        "schema": TRIAL_SCHEMA,
        "kind": "trial",
        "issuable": False,
        "source_packet_id": packet.get("packet_id"),
        "source_packet_fingerprint": packet_fingerprint(packet),
        "source_author": packet.get("author"),
        "would_be_doc_hash": document_hash(would_be_doc) if would_be_doc else None,
        "affected_locations": [_location_view(loc) for loc in affected_locations],
        "conflict_count": len(conflicts),
        "trial_status": "trial-passed" if not conflicts else "trial-conflict",
        "workspace": workspace,
        "trialed_at": trialed_at,
    }


def validate_receipt(receipt: Any) -> None:
    if not isinstance(receipt, dict):
        raise ValueError("receipt must be an object")
    if receipt.get("schema") != RECEIPT_SCHEMA:
        raise ValueError("not a merge receipt")
    if receipt.get("kind") != "commit" or not receipt.get("issuable"):
        raise ValueError("receipt is not an issuable commit proof")
    for key in ("receipt_id", "committed_doc_hash", "source_packet_fingerprint"):
        if not receipt.get(key):
            raise ValueError(f"receipt missing {key}")


def is_receipt(obj: Any) -> bool:
    return isinstance(obj, dict) and obj.get("schema") == RECEIPT_SCHEMA


def is_trial(obj: Any) -> bool:
    return isinstance(obj, dict) and obj.get("schema") == TRIAL_SCHEMA


def new_ledger() -> Dict[str, Any]:
    return {"schema": LEDGER_SCHEMA, "entries": {}}


def ledger_entry(ledger: Dict[str, Any], fingerprint: str) -> Dict[str, Any]:
    return ledger["entries"].setdefault(
        fingerprint,
        {"trial": None, "commit": None, "confirm": None},
    )


def facts(entry: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """Collapse a ledger entry into the three booleans the dispatcher asks."""
    if not entry:
        return {"trial": False, "committed": False, "confirmed": False, "receipt_id": None}
    commit = entry.get("commit")
    return {
        "trial": bool(entry.get("trial")),
        "committed": bool(commit),
        "confirmed": bool(entry.get("confirm")),
        "receipt_id": commit.get("receipt_id") if commit else None,
    }
