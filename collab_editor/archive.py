"""Month-end archiving, detached reversal certificates and archive permits.

This module is deliberately free of any import from :mod:`workspace` at import
time so that the workspace can depend on it without a cycle.  Nothing here
touches ``museum/private/``: certificates, permits, manifests and receipts are
built only from allowlisted *public* fields plus, for permits, a single exact
public range copied out of the archive cabinet.

Vocabulary mapped onto the fiction in the brief:

* ``reversal certificate`` (反转件 / 授权件) -- proof that one specific,
  already-issued public change is still reversible, carrying the exact anchor
  span, the expected current text and the later legitimate edits that must be
  preserved.
* ``archive cabinet`` (受托档案柜) -- the ``archive/`` directory that closed
  batches are moved into, leaving a manifest behind in the daily history.
* ``archive permit`` (专用许可) -- lets a new shift pull back exactly *one*
  compliant public segment from the cabinet, never the whole old book.
* ``certificate register`` (证件登记) -- the intake desk's list of verified,
  consumed or rejected reversal certificates, queryable by receipt number.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Sequence, Tuple

CERTIFICATE_SCHEMA = "collab-reversal-certificate/v1"
REGISTER_SCHEMA = "collab-reversal-register/v1"
PERMIT_SCHEMA = "collab-archive-permit/v1"
MANIFEST_SCHEMA = "collab-archive-manifest/v1"
SEGMENT_SCHEMA = "collab-archive-segment/v1"
CABINET_SCHEMA = "collab-archive-cabinet/v1"

# Public operation kinds that can be individually reversed at the intake desk.
# Merge/conflict bookkeeping has no single reversible span of its own.
REVERSIBLE_KINDS = ("edit", "withdrawal", "correction", "undo", "redo")


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def digest(value: Any) -> str:
    return "sha256:" + hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def span_of(op: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The exact public span an operation wrote, derived from public fields."""
    if op.get("kind") not in REVERSIBLE_KINDS:
        return None
    if "anchor" not in op or "inserted" not in op or "removed" not in op:
        return None
    start = int(op.get("start", 0))
    inserted = op.get("inserted", "")
    return {
        "anchor": op["anchor"],
        "start": start,
        "end": start + len(inserted),
        "removed": op.get("removed", ""),
        "inserted": inserted,
    }


def count_occurrences(text: str, needle: str) -> int:
    if not needle:
        return 0
    count = 0
    at = text.find(needle)
    while at != -1:
        count += 1
        at = text.find(needle, at + max(1, len(needle)))
    return count


def expiry_of(op_created_at: str, window_days: int) -> str:
    from datetime import datetime, timedelta, timezone

    created = datetime.fromisoformat(op_created_at)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    return (created + timedelta(days=window_days)).isoformat(timespec="seconds")


def is_expired(op_created_at: str, window_days: int, now_iso: str) -> bool:
    from datetime import datetime, timezone

    created = datetime.fromisoformat(op_created_at)
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    now = datetime.fromisoformat(now_iso)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return (now - created).days >= int(window_days)


def certificate_body(
    *,
    workspace: str,
    issued_at: str,
    op: Dict[str, Any],
    span: Dict[str, Any],
    current_text: str,
    public_rev: int,
    later_edits: Sequence[Dict[str, Any]],
    expired: bool = False,
    expires_at: Optional[str] = None,
    expired_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Build the unsigned body of a reversal certificate.

    The span is taken from the original operation, never re-derived from the
    current draft, so two identical sentences in different anchors cannot be
    confused.  ``occurrences`` in the live anchor lets the intake desk reject
    an ambiguous application instead of guessing which identical sentence to
    reverse.  Expiry is carried explicitly so the intake desk can recompute it
    even after the daily history has been archived away.
    """
    reversible = (not expired) and count_occurrences(current_text, span["inserted"]) == 1
    body = {
        "schema": CERTIFICATE_SCHEMA,
        "issued_by": workspace,
        "issued_at": issued_at,
        "op_id": op["id"],
        "op_kind": op.get("kind"),
        "author": op.get("author"),
        "base_head": op.get("base_head"),
        "op_created_at": op.get("created_at") or issued_at,
        "expires_at": expires_at,
        "anchor": span["anchor"],
        "base_start": span["start"],
        "base_end": span["end"],
        "removed": span["removed"],
        "inserted": span["inserted"],
        "expected_current": span["inserted"],
        "public_rev": int(public_rev),
        "occurrences": count_occurrences(current_text, span["inserted"]),
        "reversible": bool(reversible),
        "expired": bool(expired),
        "expired_reason": expired_reason,
        "preserve_later_edits": [
            {
                "op_id": edit.get("id"),
                "anchor": edit.get("anchor"),
                "start": edit.get("start"),
                "end": edit.get("end"),
                "inserted": edit.get("inserted"),
            }
            for edit in later_edits
        ],
    }
    body["context_hash"] = digest(
        {
            "op_id": body["op_id"],
            "op_kind": body["op_kind"],
            "author": body["author"],
            "anchor": body["anchor"],
            "base_start": body["base_start"],
            "base_end": body["base_end"],
            "removed": body["removed"],
            "inserted": body["inserted"],
        }
    )
    return body


def recompute_context_hash(cert: Dict[str, Any]) -> str:
    """Recompute the immutable original-operation context hash.

    The certificate must carry the original operation and its original
    context; the intake desk recomputes this from the certificate's own pinned
    fields (never from a reduced current draft) to prove that authority.
    """
    return digest(
        {
            "op_id": cert.get("op_id"),
            "op_kind": cert.get("op_kind"),
            "author": cert.get("author"),
            "anchor": cert.get("anchor"),
            "base_start": cert.get("base_start"),
            "base_end": cert.get("base_end"),
            "removed": cert.get("removed"),
            "inserted": cert.get("inserted"),
        }
    )


def sign(body: Dict[str, Any], secret: str) -> str:
    return "mac:sha256:" + hashlib.sha256(
        (secret + "|" + digest(body)).encode("utf-8")
    ).hexdigest()


def certificate_signature_payload(cert: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in cert.items() if k != "signature"}


def make_certificate(body: Dict[str, Any], secret: str) -> Dict[str, Any]:
    cert = dict(body)
    cert["signature"] = sign(body, secret)
    return cert


def verify_certificate(cert: Dict[str, Any], secret: str) -> bool:
    if not isinstance(cert, dict):
        return False
    given = cert.get("signature")
    if not given:
        return False
    expected = sign(certificate_signature_payload(cert), secret)
    return given == expected


def blocked_public_ops(
    span: Optional[Dict[str, Any]], later_edits: Sequence[Dict[str, Any]]
) -> List[Dict[str, Any]]:
    """Later legitimate edits that overlap (or would disambiguate) the target.

    The reversal may still proceed when the reverse span is unique; it is
    *blocked* when another issued edit removed the exact text the reversal
    would re-insert, or when the expected current text is no longer unique.
    ``span`` is ``{anchor,start,end,removed,inserted[,op_id]}``.
    """
    if span is None:
        return []
    blockers: List[Dict[str, Any]] = []
    for edit in later_edits:
        if edit.get("id") == span.get("op_id"):
            continue
        if edit.get("anchor") != span["anchor"]:
            continue
        start = edit.get("start")
        end = edit.get("end")
        if start is None or end is None:
            continue
        # A later edit occupies the target span.
        if int(start) < span["end"] and span["start"] < int(end):
            blockers.append(
                {
                    "op_id": edit.get("id"),
                    "reason": "later-edit-overlaps-target-span",
                    "start": int(start),
                    "end": int(end),
                }
            )
        # A later edit replaced the very text we intend to re-insert.
        elif edit.get("removed") == span["inserted"] and span["inserted"]:
            blockers.append(
                {
                    "op_id": edit.get("id"),
                    "reason": "later-edit-removed-target-text",
                    "start": int(start),
                    "end": int(end),
                }
            )
    return blockers


def permit_signature_payload(permit: Dict[str, Any]) -> Dict[str, Any]:
    return {k: v for k, v in permit.items() if k != "signature"}


def make_permit(permit: Dict[str, Any], secret: str) -> Dict[str, Any]:
    permit = dict(permit)
    permit["signature"] = sign(permit_signature_payload(permit), secret)
    return permit


def verify_permit(permit: Dict[str, Any], secret: str) -> bool:
    given = permit.get("signature")
    if not given:
        return False
    return given == sign(permit_signature_payload(permit), secret)


def segment_digest(segment: Dict[str, Any]) -> str:
    return digest(
        {
            "batch": segment.get("batch"),
            "anchor": segment.get("anchor"),
            "text": segment.get("text"),
            "public_rev": segment.get("public_rev"),
        }
    )


def split_into_public_segments(
    doc: Dict[str, Any], *, batch: str, public_rev: int
) -> Tuple[Dict[str, Dict[str, Any]], List[Dict[str, Any]]]:
    """Turn a document into one cabinet segment per public anchor."""
    segments: Dict[str, Dict[str, Any]] = {}
    manifest_segments: List[Dict[str, Any]] = []
    for anchor in doc["anchors"]:
        segment = {
            "schema": SEGMENT_SCHEMA,
            "batch": batch,
            "anchor": anchor["id"],
            "text": anchor["text"],
            "public_rev": int(public_rev),
        }
        segment["digest"] = segment_digest(segment)
        segments[anchor["id"]] = segment
        manifest_segments.append(
            {
                "anchor": anchor["id"],
                "digest": segment["digest"],
                "length": len(anchor["text"]),
            }
        )
    return segments, manifest_segments
