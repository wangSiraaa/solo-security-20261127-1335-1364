"""Delegation warrants for a substitute reader.

A warrant is the "代班凭单" the issuing desk hands to another machine: it pins
*who* may act, *for which real person*, *at which post*, *on which shift
generation*, and *which concrete reading items*.  It is sealed with the same
trusted test sealer as the duty tape, so a receiving machine only honours a
warrant whose receipt verifies.

Two business models are supported, matching the two that can be granted from
the actual issued duty data:

``open``
    Signed *before* the reader is on station.  It cannot name case numbers
    (the reader has not chosen yet) and therefore carries only a bounded
    selectable set: item classes, an optional case whitelist, a mandatory
    custodian-approval flag, and a hard cap of one deliverable item.  This can
    take a freshly registered C5 but can never take a C9 (逐案 approvals are
    excluded by class and require per-case supervisor sign-off).

``case_specific``
    Names explicit approved cases; the supervisor supplies the case number
    ahead of time.  It can cover a C9 (two-case) but only the one named case;
    a same-day C5 with no supervisor available can only be left as a recorded
    pending item.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Sequence

from .canonical import canonical_bytes, sha256_bytes
from .sealer import TestSealer

WARRANT_SCHEMA = "duty-tape.warrant/v1"
WARRANT_RECEIPT_SCHEMA = "duty-tape.warrant-receipt/v1"
VALID_MODES = ("open", "case_specific")


class WarrantError(ValueError):
    pass


def warrant_payload(
    *,
    warrant_id: str,
    mode: str,
    post: str,
    shift: str,
    original_person_id: str,
    delegate_person_id: str,
    shift_artifact_id: str,
    shift_digest: str,
    item_classes: Sequence[str],
    case_whitelist: Sequence[str] | None = None,
    allow_custodian_approval: bool = False,
    approval_signers: Sequence[str] | None = None,
    page_pins: Sequence[Dict[str, Any]] | None = None,
    max_items: int = 1,
    valid_from: str | None = None,
    valid_until: str | None = None,
    issued_at: str,
    issued_by: str = "shift-supervisor",
) -> Dict[str, Any]:
    """Build the canonical payload that gets sealed.

    The payload is content-addressed (``warrant_digest``) and is exactly what a
    later machine re-derives when it verifies "this is the warrant I was given".
    """
    if mode not in VALID_MODES:
        raise WarrantError(f"unknown warrant mode: {mode!r}")
    if max_items < 1:
        raise WarrantError("max_items must be at least 1")
    cases = sorted({str(c).strip() for c in (case_whitelist or []) if str(c).strip()})
    if mode == "open" and cases:
        # Open delegation is signed before the case is known.
        raise WarrantError("open delegation must not name specific cases")
    if mode == "case_specific" and not cases:
        raise WarrantError("case-specific delegation needs at least one case")
    if "approval_required" in item_classes and not allow_custodian_approval:
        raise WarrantError(
            "an item class that needs custodian approval must set allow_custodian_approval"
        )
    pins = sorted(
        (
            {
                "case_id": str(p["case_id"]),
                "version": int(p["version"]),
                "digest": str(p["digest"]),
            }
            for p in (page_pins or [])
        ),
        key=lambda p: (p["case_id"], p["version"]),
    )
    if pins and mode == "open":
        # Pinning an exact historical page assumes the case is known up front,
        # which the open model explicitly does not do.
        raise WarrantError("open delegation must not pin specific page versions")
    payload: Dict[str, Any] = {
        "schema": WARRANT_SCHEMA,
        "warrant_id": warrant_id,
        "mode": mode,
        "post": post,
        "shift": shift,
        "original_person_id": original_person_id,
        "delegate_person_id": delegate_person_id,
        "shift_artifact_id": shift_artifact_id,
        "shift_digest": shift_digest,
        "item_classes": sorted({str(c) for c in item_classes}),
        "case_whitelist": cases,
        "page_pins": pins,
        "allowances": {
            "allow_custodian_approval": bool(allow_custodian_approval),
            "approval_signers": sorted({str(s) for s in (approval_signers or [])}),
        },
        "max_items": int(max_items),
        "valid_from": valid_from,
        "valid_until": valid_until,
        "issued_at": issued_at,
        "issued_by": issued_by,
    }
    payload["warrant_digest"] = sha256_bytes(canonical_bytes(payload))
    return payload


def build_warrant(sealer: TestSealer, **kwargs: Any) -> Dict[str, Any]:
    """Return ``{"payload": ..., "receipt": ...}`` with a trusted seal."""
    payload = warrant_payload(**kwargs)
    receipt = sealer.seal({**payload, "schema": WARRANT_RECEIPT_SCHEMA})
    return {"payload": payload, "receipt": receipt}


def verify_warrant(sealer: TestSealer, warrant: Dict[str, Any]) -> Dict[str, Any]:
    """Verify seal + internal consistency; return the payload."""
    if not isinstance(warrant, dict):
        raise WarrantError("warrant must be an object")
    payload = warrant.get("payload")
    receipt = warrant.get("receipt")
    if not isinstance(payload, dict) or not isinstance(receipt, dict):
        raise WarrantError("warrant needs payload and receipt")
    if payload.get("schema") != WARRANT_SCHEMA:
        raise WarrantError("bad warrant schema")
    verified = sealer.verify(receipt)
    if verified.get("schema") != WARRANT_RECEIPT_SCHEMA:
        raise WarrantError("not a warrant receipt")
    for key, value in payload.items():
        if key == "schema":
            # payload.schema is the warrant schema; receipt.schema is the
            # receipt schema — both are checked separately above.
            continue
        if verified.get(key) != value:
            raise WarrantError(f"receipt does not match warrant field {key!r}")
    claimed = payload.get("warrant_digest")
    bare = {k: v for k, v in payload.items() if k != "warrant_digest"}
    if claimed != sha256_bytes(canonical_bytes(bare)):
        raise WarrantError("warrant digest does not match its content")
    if payload.get("mode") not in VALID_MODES:
        raise WarrantError("bad warrant mode")
    return payload


def clone_warrant_receipt(sealer: TestSealer, warrant: Dict[str, Any]) -> Dict[str, Any]:
    """Explicitly re-verify, then hand the *same* signed warrant to another
    machine unchanged.  Delegation to another machine is not re-signing as a
    different person: the delegated person stays the delegate."""
    verify_warrant(sealer, warrant)
    return json.loads(json.dumps(warrant))


def write_warrant(path: str | Path, sealer: TestSealer, warrant: Dict[str, Any]) -> Path:
    verify_warrant(sealer, warrant)
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(warrant, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return p


def load_warrant(path: str | Path, sealer: TestSealer) -> Dict[str, Any]:
    warrant = json.loads(Path(path).read_text(encoding="utf-8"))
    verify_warrant(sealer, warrant)
    return warrant


__all__ = [
    "WARRANT_SCHEMA",
    "WarrantError",
    "build_warrant",
    "clone_warrant_receipt",
    "load_warrant",
    "verify_warrant",
    "warrant_payload",
    "write_warrant",
]
