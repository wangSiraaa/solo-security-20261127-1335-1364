"""Narrow consent excerpts for disclosing a few approved private characters.

The museum owns private annotations.  An author may approve *only an exact
contiguous segment* of one annotation for one specific session and one reserved
printing frame.  That approval is turned into a deliberately narrow "excerpt"
artifact (a 摘件) that can cross the trust boundary.

The excerpt is allowlisted by construction.  It never carries the full
annotation, neighbouring characters, absolute full-text offsets, revision
counts, or internal ``MX-`` / ``PV-`` ids.  It is bound to a consent id and a
digest so that an identical string appearing without a matching authorization
cannot be attributed by guessing.

Two consent lifecycles share the same consent boundary:

``frozen``   A minimal excerpt and a deadline are frozen at signature.  Later
             annotation edits/moves do not change it; it is an independent
             manuscript and every amendment/withdrawal must refer to the
             first issued excerpt id.

``reissue``  The signature pins the annotation version and exact segment at
             that moment.  Right before each real print grant a fresh
             certificate is minted containing only the approved part.  The
             pinned source snapshot and every previously minted certificate are
             retained as accessible evidence.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, Iterable, List, Optional, Sequence

from .privacy import SENSITIVE_MARKERS

EXCERPT_SCHEMA = "collab-consent-excerpt/v1"
REGISTRY_SCHEMA = "collab-consent-registry/v1"
RECEIPT_SCHEMA = "collab-print-receipt/v1"

ATTRIBUTION_MODES = ("suffix", "prefix", "byline")

# Fields that participate in the excerpt digest.  Only these (plus schema and
# digest) may appear in an excerpt; anything else is rejected so that callers
# cannot smuggle private context through a "helpful" extra key.
DIGEST_FIELDS = (
    "excerpt_id",
    "consent_id",
    "frame",
    "frame_anchor",
    "session",
    "segment",
    "attribution",
    "attribution_mode",
    "created_at",
    "deadline",
    "policy",
)

EXCERPT_KEYS = frozenset(DIGEST_FIELDS) | {"schema", "digest"}

# A registry entry travels with a real outgoing packet.  It repeats only the
# approved public segment and the identifiers needed to recognise the excerpt.
REGISTRY_FIELDS = (
    "consent_id",
    "excerpt_id",
    "digest",
    "frame",
    "frame_anchor",
    "session",
    "segment",
    "attribution",
    "attribution_mode",
    "created_at",
    "deadline",
)


def _canonical(fields: Dict[str, Any]) -> str:
    payload = {key: fields.get(key) for key in DIGEST_FIELDS}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def excerpt_digest(fields: Dict[str, Any]) -> str:
    return "sha256:" + hashlib.sha256(_canonical(fields).encode("utf-8")).hexdigest()


def build_excerpt(
    *,
    excerpt_id: str,
    consent_id: str,
    frame: str,
    frame_anchor: str,
    session: str,
    segment: str,
    attribution: str = "",
    attribution_mode: str = "suffix",
    created_at: str,
    deadline: Optional[str] = None,
    policy: str = "exact-segment-only",
) -> Dict[str, Any]:
    if not segment:
        raise ValueError("an excerpt must approve at least one character")
    if attribution_mode not in ATTRIBUTION_MODES:
        raise ValueError(f"unknown attribution mode: {attribution_mode}")
    fields: Dict[str, Any] = {
        "excerpt_id": excerpt_id,
        "consent_id": consent_id,
        "frame": frame,
        "frame_anchor": frame_anchor,
        "session": session,
        "segment": segment,
        "attribution": attribution,
        "attribution_mode": attribution_mode,
        "created_at": created_at,
        "deadline": deadline,
        "policy": policy,
    }
    fields["digest"] = excerpt_digest(fields)
    artifact = {"schema": EXCERPT_SCHEMA, **fields}
    validate_excerpt(artifact)
    return artifact


def validate_excerpt(excerpt: Any) -> None:
    """Reject anything that is not a strictly narrow, self-consistent excerpt."""
    if not isinstance(excerpt, dict):
        raise ValueError("excerpt must be an object")
    if excerpt.get("schema") != EXCERPT_SCHEMA:
        raise ValueError("not a consent excerpt")
    extra = set(excerpt) - EXCERPT_KEYS
    if extra:
        raise ValueError(f"unexpected excerpt fields: {sorted(extra)}")
    for key in DIGEST_FIELDS:
        if key not in excerpt:
            raise ValueError(f"excerpt is missing {key!r}")
    if not isinstance(excerpt["segment"], str) or not excerpt["segment"]:
        raise ValueError("excerpt segment must be non-empty text")
    if excerpt["attribution_mode"] not in ATTRIBUTION_MODES:
        raise ValueError(f"unknown attribution mode: {excerpt['attribution_mode']}")
    recomputed = excerpt_digest(excerpt)
    if excerpt.get("digest") != recomputed:
        raise ValueError("excerpt digest does not match its contents")
    blob = json.dumps(excerpt, ensure_ascii=False)
    for marker in SENSITIVE_MARKERS:
        if marker and marker in blob:
            raise ValueError(f"excerpt contains a private marker {marker!r}")


def registry_entry(excerpt: Dict[str, Any]) -> Dict[str, Any]:
    validate_excerpt(excerpt)
    return {key: excerpt.get(key) for key in REGISTRY_FIELDS if key in excerpt}


def validate_registry_entry(entry: Any) -> None:
    if not isinstance(entry, dict):
        raise ValueError("registry entry must be an object")
    extra = set(entry) - set(REGISTRY_FIELDS)
    if extra:
        raise ValueError(f"unexpected registry fields: {sorted(extra)}")
    for key in ("consent_id", "excerpt_id", "digest", "segment"):
        if not entry.get(key):
            raise ValueError(f"registry entry is missing {key!r}")


def authorization_matches(excerpt: Dict[str, Any], authorizations: Any) -> bool:
    """True only if the real packet explicitly authorizes this exact excerpt."""
    if not isinstance(authorizations, Sequence) or isinstance(authorizations, (str, bytes)):
        return False
    for entry in authorizations:
        try:
            validate_registry_entry(entry)
        except ValueError:
            continue
        if (
            entry.get("excerpt_id") == excerpt.get("excerpt_id")
            and entry.get("consent_id") == excerpt.get("consent_id")
            and entry.get("digest") == excerpt.get("digest")
            and entry.get("segment") == excerpt.get("segment")
            and entry.get("frame") == excerpt.get("frame")
            and entry.get("frame_anchor") == excerpt.get("frame_anchor")
            and entry.get("session") == excerpt.get("session")
        ):
            return True
    return False


def render_attribution(segment: str, attribution: str, mode: str) -> str:
    if not attribution:
        return segment
    if mode == "suffix":
        return f"{segment}（{attribution}）"
    if mode == "prefix":
        return f"{attribution}：{segment}"
    if mode == "byline":
        return f"{segment}\n——{attribution}"
    raise ValueError(f"unknown attribution mode: {mode}")
