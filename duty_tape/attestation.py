"""Cross-location "it really is two people" attestation.

We implement Option 2 from the brief: the two locations' duty-book custodians
co-verify *this ticket only, on the spot*, each producing a genuine receipt
sealed with that location's own device.  The return post never receives a
correspondence table; it only receives a checkable conclusion.

How the conclusion stays checkable without a roster
---------------------------------------------------
Each location receipt commits to a *natural person* as

    person_commitment = H(person_id || challenge || scope)

where ``challenge`` is a one-night, single-use nonce agreed by the two
custodians for this ticket, and ``scope`` is the original delegation / shift /
slip / box-seal.  The receipt carries the commitment (opaque) and never a
name or clock-in number.  Two receipts therefore certify "two distinct
people" exactly when their commitments differ and their scopes and challenges
agree; no shared identity column and no stored roster is needed.  The same
natural person signing at the other location under a different clock-in
number still produces the *same* commitment, so the check fails and the
return stops even though the paper looks like two people.

Binding old proofs
------------------
Receipts and the conclusion include ``delegation_id``, ``shift``, ``slip``,
``box_seal`` and ``batch``.  Verification rejects any receipt whose scope
differs from the ticket being processed, so an old proof cannot be replayed
for another return.  The challenge is single use and expires at the end of
the authorised night.

Offline locations
-----------------
A conclusion needs two receipts from two *distinct* locations.  If only one
location can be reached, only one receipt exists, no valid conclusion can be
formed, and the return post refuses to combine evidence on its own.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .canonical import canonical_bytes, sha256_bytes
from .sealer import TestSealer

RECEIPT_SCHEMA = "duty-return.attestation-receipt/v1"
CONCLUSION_SCHEMA = "duty-return.attestation-conclusion/v1"

CH_RECEIPT_INVALID = "receipt_invalid"
CH_RECEIPT_SCOPE_MISMATCH = "receipt_scope_mismatch"
CH_NOT_TWO_LOCATIONS = "not_two_distinct_locations"
CH_SAME_PERSON = "same_natural_person"
CH_WINDOW_EXPIRED = "authorization_window_expired"
CH_CHALLENGE_MISMATCH = "challenge_mismatch"
CH_ONE_SIDED = "only_one_location_online"
CH_CHALLENGE_REUSED = "challenge_already_used"


class AttestationError(RuntimeError):
    pass


def _derive_location_key(base_key: bytes, location: str) -> bytes:
    """Deterministic per-location signing key.

    In production each site would hold its own asymmetric device; here we
    derive a distinct symmetric key so a receipt genuinely belongs to one
    location.  Both the issuing side and the return post can derive it from
    the shared test root.
    """
    return hmac.new(base_key, b"duty-return-location:" + location.encode("utf-8"), hashlib.sha256).digest()


def _person_commitment(person_id: str, challenge: str, scope: Dict[str, str]) -> str:
    payload = {
        "person_id": str(person_id).strip(),
        "challenge": str(challenge).strip(),
        "scope": {k: str(scope.get(k, "")).strip() for k in ("slip", "box_seal", "shift", "batch", "delegation_id")},
    }
    return sha256_bytes(canonical_bytes(payload))


def _scope_dict(slip: str, box_seal: str, shift: str, batch: str, delegation_id: str) -> Dict[str, str]:
    return {
        "slip": str(slip).strip(),
        "box_seal": str(box_seal).strip(),
        "shift": str(shift).strip(),
        "batch": str(batch).strip(),
        "delegation_id": str(delegation_id).strip(),
    }


@dataclass
class LocationReceipt:
    """One location's genuine co-verification receipt (commitment only)."""

    location: str
    custodian: str
    slot: str
    role: str
    person_commitment: str
    scope: Dict[str, str]
    challenge: str
    return_id: str
    issued_at: str
    valid_until: str
    receipt: Dict[str, Any] = field(default_factory=dict)

    def signed_payload(self) -> Dict[str, Any]:
        return {
            "schema": RECEIPT_SCHEMA,
            "location": self.location,
            "custodian": self.custodian,
            "slot": self.slot,
            "role": self.role,
            "person_commitment": self.person_commitment,
            "scope": self.scope,
            "challenge": self.challenge,
            "return_id": self.return_id,
            "issued_at": self.issued_at,
            "valid_until": self.valid_until,
        }

    def to_dict(self) -> Dict[str, Any]:
        out = self.signed_payload()
        out["receipt"] = self.receipt
        return out

    @classmethod
    def from_dict(cls, obj: Dict[str, Any]) -> "LocationReceipt":
        return cls(
            location=str(obj.get("location", "")).strip(),
            custodian=str(obj.get("custodian", "")).strip(),
            slot=str(obj.get("slot", "")).strip(),
            role=str(obj.get("role", "")).strip(),
            person_commitment=str(obj.get("person_commitment", "")).strip(),
            scope=dict(obj.get("scope", {})),
            challenge=str(obj.get("challenge", "")).strip(),
            return_id=str(obj.get("return_id", "")).strip(),
            issued_at=str(obj.get("issued_at", "")).strip(),
            valid_until=str(obj.get("valid_until", "")).strip(),
            receipt=dict(obj.get("receipt", {})),
        )


class AttestationAuthority:
    """Co-verifies two locations' receipts into a single conclusion."""

    def __init__(self, base_sealer: Optional[TestSealer] = None, *, base_key: Optional[bytes] = None) -> None:
        self.base_sealer = base_sealer or TestSealer()
        self.base_key = base_key if base_key is not None else self.base_sealer.key
        self._used_challenges: Dict[str, str] = {}

    def sealer_for(self, location: str) -> TestSealer:
        return TestSealer(
            key=_derive_location_key(self.base_key, location),
            sealer_id=f"location-sealer::{location}",
        )

    # ------------------------------------------------------------- issuing
    def issue_receipt(
        self,
        *,
        location: str,
        custodian: str,
        slot: str,
        role: str,
        person_id: str,
        slip: str,
        box_seal: str,
        shift: str,
        batch: str,
        delegation_id: str,
        challenge: str,
        return_id: str,
        issued_at: str,
        valid_until: str,
    ) -> LocationReceipt:
        if not person_id:
            raise AttestationError("a location receipt requires a natural-person identity")
        scope = _scope_dict(slip, box_seal, shift, batch, delegation_id)
        rec = LocationReceipt(
            location=location,
            custodian=custodian,
            slot=slot,
            role=role,
            person_commitment=_person_commitment(person_id, challenge, scope),
            scope=scope,
            challenge=challenge,
            return_id=return_id,
            issued_at=issued_at,
            valid_until=valid_until,
        )
        rec.receipt = self.sealer_for(location).seal(rec.signed_payload())
        return rec

    # ---------------------------------------------------------- verifying
    def verify_receipt(self, rec: LocationReceipt) -> Dict[str, Any]:
        try:
            payload = self.sealer_for(rec.location).verify(rec.receipt)
        except Exception as e:  # ReceiptError or malformed
            raise AttestationError(f"{CH_RECEIPT_INVALID}: {e}") from e
        expected = rec.signed_payload()
        if payload.get("schema") != RECEIPT_SCHEMA:
            raise AttestationError(f"{CH_RECEIPT_INVALID}: wrong schema")
        for key, value in expected.items():
            if key == "schema":
                continue
            if payload.get(key) != value:
                raise AttestationError(f"{CH_RECEIPT_INVALID}: receipt field {key!r} mismatch")
        return payload

    def expected_commitment(self, person_id: str, challenge: str, scope: Dict[str, str]) -> str:
        return _person_commitment(person_id, challenge, scope)

    def co_verify(
        self,
        receipts: Sequence[LocationReceipt | Dict[str, Any]],
        *,
        now: str,
        slip: str,
        box_seal: str,
        shift: str,
        batch: str,
        delegation_id: str,
        expected_return_id: str = "",
    ) -> Dict[str, Any]:
        """Combine receipts into a conclusion, or raise with a reason code.

        ``now`` is an ISO-8601 string; the caller is responsible for using a
        comparable representation (the exercise uses UTC ``...+00:00``).
        """
        recs = [r if isinstance(r, LocationReceipt) else LocationReceipt.from_dict(r) for r in receipts]
        if len(recs) < 2:
            raise AttestationError(CH_ONE_SIDED)

        scope = _scope_dict(slip, box_seal, shift, batch, delegation_id)
        verified: List[LocationReceipt] = []
        for rec in recs:
            self.verify_receipt(rec)
            if {k: str(rec.scope.get(k, "")) for k in scope} != scope:
                raise AttestationError(CH_RECEIPT_SCOPE_MISMATCH)
            if expected_return_id and rec.return_id != expected_return_id:
                raise AttestationError(CH_RECEIPT_SCOPE_MISMATCH)
            verified.append(rec)

        locations = sorted({r.location for r in verified})
        if len(locations) < 2:
            raise AttestationError(CH_NOT_TWO_LOCATIONS)

        challenges = {r.challenge for r in verified}
        if len(challenges) != 1:
            raise AttestationError(CH_CHALLENGE_MISMATCH)
        challenge = challenges.pop()

        commitments = {r.person_commitment for r in verified}
        if len(commitments) < 2:
            raise AttestationError(CH_SAME_PERSON)

        for r in verified:
            if r.valid_until and _iso_after(now, r.valid_until):
                raise AttestationError(CH_WINDOW_EXPIRED)

        prior = self._used_challenges.get(challenge)
        if prior is not None and prior != expected_return_id:
            raise AttestationError(CH_CHALLENGE_REUSED)

        return {
            "schema": CONCLUSION_SCHEMA,
            "ok": True,
            "return_id": expected_return_id or verified[0].return_id,
            "scope": scope,
            "challenge": challenge,
            "locations": locations,
            "person_count": len(commitments),
            "distinct_persons": True,
            "valid_until": min((r.valid_until for r in verified if r.valid_until), default=""),
            "receipts": [r.to_dict() for r in verified],
            "conclusion_digest": sha256_bytes(
                canonical_bytes(
                    {
                        "return_id": expected_return_id or verified[0].return_id,
                        "scope": scope,
                        "challenge": challenge,
                        "commitments": sorted(commitments),
                        "locations": locations,
                    }
                )
            ),
        }

    def consume(self, conclusion: Dict[str, Any], *, return_id: str) -> None:
        """Mark a challenge as used for exactly one return."""
        challenge = conclusion.get("challenge", "")
        if challenge:
            self._used_challenges[challenge] = return_id

    # ----------------------------------------------- return-post validation
    @staticmethod
    def validate_conclusion(
        conclusion: Dict[str, Any],
        *,
        authority: "AttestationAuthority",
        now: str,
        slip: str,
        box_seal: str,
        shift: str,
        batch: str,
        delegation_id: str,
        expected_return_id: str = "",
    ) -> Dict[str, Any]:
        """Independent check a custody post can run over only a conclusion.

        The custody post never needs names or a roster: it re-verifies every
        carried receipt with the location keys, then re-checks distinct
        locations, distinct commitments, matching scope and the night window.
        """
        if conclusion.get("schema") != CONCLUSION_SCHEMA:
            raise AttestationError(f"{CH_RECEIPT_INVALID}: wrong conclusion schema")
        recs = [LocationReceipt.from_dict(r) for r in conclusion.get("receipts", [])]
        if len(recs) < 2:
            raise AttestationError(CH_ONE_SIDED)
        scope = _scope_dict(slip, box_seal, shift, batch, delegation_id)
        for rec in recs:
            authority.verify_receipt(rec)
            if {k: str(rec.scope.get(k, "")) for k in scope} != scope:
                raise AttestationError(CH_RECEIPT_SCOPE_MISMATCH)
            if expected_return_id and rec.return_id != expected_return_id:
                raise AttestationError(CH_RECEIPT_SCOPE_MISMATCH)
            if rec.valid_until and _iso_after(now, rec.valid_until):
                raise AttestationError(CH_WINDOW_EXPIRED)
        locations = {r.location for r in recs}
        if len(locations) < 2:
            raise AttestationError(CH_NOT_TWO_LOCATIONS)
        if len({r.challenge for r in recs}) != 1:
            raise AttestationError(CH_CHALLENGE_MISMATCH)
        if len({r.person_commitment for r in recs}) < 2:
            raise AttestationError(CH_SAME_PERSON)
        return {
            "ok": True,
            "person_count": len({r.person_commitment for r in recs}),
            "locations": sorted(locations),
            "return_id": expected_return_id or conclusion.get("return_id", ""),
        }


def _iso_after(now: str, deadline: str) -> bool:
    """Compare two ISO-8601 strings in the same timezone form."""
    from datetime import datetime

    def parse(value: str) -> datetime:
        return datetime.fromisoformat(value)

    try:
        return parse(now) > parse(deadline)
    except ValueError:
        # If either side is not parseable, fail closed.
        return True
