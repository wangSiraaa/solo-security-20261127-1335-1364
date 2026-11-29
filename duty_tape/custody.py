"""Custody post: independent offline state for physical evidence handover.

The custody post keeps its own record of what physically arrived, the risk
level of the return window, and the current handover state.  It reads the
issuing desk's authorization and its own sealed physical evidence from the
normal recovery entry point (``RecoveryTerminal.feed_*``), never from a side
channel, and it decides between:

* ``normal``     - open the ordinary window and hand over;
* ``dual_only``  - only open the dual-witness window (attestation required);
* ``retain``     - keep the evidence, do not hand over.

A real handover is recorded locally so that, after the window is closed and
reopened, a claimant can look up by acceptance number which item was returned.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Sequence

from .attestation import AttestationAuthority, AttestationError
from .receiver import utc_now
from .returns import (
    find_authorizations,
    parse_authorization,
    votes_from_body,
)
from .witness import POLICY_ANTI_LOSS, POLICY_NORMAL, analyze_return

EVIDENCE_KIND = "physical_seal"
EVIDENCE_SCHEMA = "duty-return.physical-evidence/v1"

WINDOW_NORMAL = "normal"
WINDOW_DUAL = "dual_only"
WINDOW_RETAIN = "retain"

HANDOVER_PENDING = "pending"
HANDOVER_RELEASED = "released"
HANDOVER_RETAINED = "retained"

RISK_LOW = "low"
RISK_HIGH = "high"


class CustodyError(RuntimeError):
    pass


def _read_evidence_body(artifact: Dict[str, Any]) -> Dict[str, Any]:
    if artifact.get("header", {}).get("kind") != EVIDENCE_KIND:
        raise CustodyError("artifact is not physical evidence")
    body = json.loads(artifact["body"].strip())
    if body.get("schema") != EVIDENCE_SCHEMA:
        raise CustodyError("unexpected physical evidence schema")
    return body


class PhysicalEvidence:
    """A sealed physical-evidence record read from the normal entry point."""

    def __init__(self, artifact: Dict[str, Any]):
        self.artifact = artifact
        self.body = _read_evidence_body(artifact)
        self.digest = artifact["digest"]
        self.artifact_id = artifact["artifact_id"]

    @property
    def return_id(self) -> str:
        return self.body.get("return_id", "")

    @property
    def slip(self) -> str:
        return self.body.get("slip", "")

    @property
    def box_seal(self) -> str:
        return self.body.get("box_seal", "")

    @property
    def field_seal(self) -> str:
        return self.body.get("field_seal", "")

    @property
    def acceptance_no(self) -> str:
        return self.body.get("acceptance_no", "")

    @property
    def item(self) -> str:
        return self.body.get("item", "")

    def to_dict(self) -> Dict[str, Any]:
        return dict(self.body)


def build_evidence_body(
    *,
    return_id: str,
    slip: str,
    box_seal: str,
    field_seal: str,
    acceptance_no: str,
    item: str,
    locker_id: str = "",
    batch: str = "",
    shift: str = "",
    received_at: str = "",
    custodian: str = "",
    notes: str = "",
) -> str:
    body = {
        "schema": EVIDENCE_SCHEMA,
        "return_id": return_id,
        "slip": slip,
        "box_seal": box_seal,
        "field_seal": field_seal,
        "acceptance_no": acceptance_no,
        "item": item,
        "locker_id": locker_id,
        "batch": batch,
        "shift": shift,
        "received_at": received_at,
        "custodian": custodian,
        "notes": notes,
    }
    return json.dumps(body, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


@dataclass
class Decision:
    window: str
    reasons: List[str] = field(default_factory=list)
    authorization: Dict[str, Any] = field(default_factory=dict)
    evidence: Dict[str, Any] = field(default_factory=dict)
    analysis: Dict[str, Any] = field(default_factory=dict)
    attestation: Dict[str, Any] = field(default_factory=dict)
    physical_ok: bool = False
    witness_ok: bool = False
    attestation_ok: bool = False
    risk: str = RISK_LOW

    def to_dict(self) -> Dict[str, Any]:
        return {
            "window": self.window,
            "risk": self.risk,
            "reasons": list(self.reasons),
            "authorization": self.authorization,
            "evidence": self.evidence,
            "analysis": self.analysis,
            "attestation": self.attestation,
            "physical_ok": self.physical_ok,
            "witness_ok": self.witness_ok,
            "attestation_ok": self.attestation_ok,
        }


class CustodyPost:
    """Independent offline custody state and handover ledger."""

    STATE_SCHEMA = "duty-return.custody-state/v1"

    def __init__(
        self,
        terminal,
        *,
        attester: Optional[AttestationAuthority] = None,
        clock=utc_now,
    ) -> None:
        self.terminal = terminal
        self.clock = clock
        self.attester = attester or AttestationAuthority()
        self.state_path = terminal.root / "custody" / "state.json"
        self.events_path = terminal.root / "custody" / "handover.jsonl"
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self._state = self._load()

    # ------------------------------------------------------------------ state
    def _load(self) -> Dict[str, Any]:
        if self.state_path.exists():
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        return {"schema": self.STATE_SCHEMA, "tickets": {}, "handovers": {}}

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self._state, f, ensure_ascii=False, sort_keys=True, indent=2)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.state_path)

    def _append_event(self, event: Dict[str, Any]) -> None:
        with self.events_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def events(self) -> List[Dict[str, Any]]:
        if not self.events_path.exists():
            return []
        out = []
        with self.events_path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    out.append(json.loads(line))
        return out

    # -------------------------------------------------------------- evidence
    def evidence_records(self) -> List[PhysicalEvidence]:
        out = []
        for art in self.terminal.verified_artifacts():
            if art["header"].get("kind") == EVIDENCE_KIND:
                out.append(PhysicalEvidence(art))
        out.sort(key=lambda e: (e.return_id, e.acceptance_no))
        return out

    def evidence_for(self, return_id: str) -> List[PhysicalEvidence]:
        return [e for e in self.evidence_records() if e.return_id == return_id]

    # ----------------------------------------------------------- authorizations
    def authorization_records(self) -> List[Dict[str, Any]]:
        return find_authorizations(self.terminal)

    def authorization_for(self, return_id: str) -> Optional[Dict[str, Any]]:
        best: Optional[Dict[str, Any]] = None
        for art in self.authorization_records():
            body = parse_authorization(art)
            if body.get("return_id") != return_id:
                continue
            if best is None or int(body.get("generation", 1)) > int(parse_authorization(best).get("generation", 1)):
                best = art
        return best

    # --------------------------------------------------------------- decision
    def evaluate(
        self,
        return_id: str,
        *,
        now: Optional[str] = None,
        attestation: Optional[Dict[str, Any]] = None,
        attestation_receipts: Optional[Sequence[Dict[str, Any]]] = None,
        expected_acceptance_no: Optional[str] = None,
    ) -> Decision:
        """Decide the window for one return from authorization + evidence."""
        now = now or self.clock()
        auth_art = self.authorization_for(return_id)
        if auth_art is None:
            raise CustodyError(f"no verified return authorization for {return_id}")
        body = parse_authorization(auth_art)

        evid = self.evidence_for(return_id)
        evidence = evid[0] if evid else None

        decision = Decision(window=WINDOW_RETAIN)
        decision.authorization = {
            "artifact_id": auth_art["artifact_id"],
            "digest": auth_art["digest"],
            "generation": body.get("generation"),
            "granted": body.get("granted"),
            "policy": body.get("policy"),
            "return_id": body.get("return_id"),
            "box_seal": body.get("box_seal"),
            "field_seal": body.get("field_seal"),
            "requires_attestation": body.get("requires_attestation"),
            "resubmission": body.get("resubmission"),
        }

        # 1. Re-run the witness analysis independently on the desk's facts.
        analysis = analyze_return(
            body.get("signatures", []),
            posts=body.get("posts", []),
            delegations=body.get("delegations", []),
            policy=body.get("policy", POLICY_NORMAL),
            slip=body.get("slip", ""),
            box_seal=body.get("box_seal", ""),
            shift=body.get("shift", ""),
            batch=body.get("batch", ""),
        )
        decision.analysis = analysis.to_dict()
        decision.witness_ok = analysis.ok

        multi_location = len({v["location"] for v in votes_from_body(body) if v.get("location")}) > 1
        decision.risk = self.risk_level(body.get("policy", POLICY_NORMAL), analysis.person_count, multi_location)

        if not body.get("granted") or not analysis.ok:
            decision.reasons.append("witness_authorization_invalid")
            decision.evidence = evidence.to_dict() if evidence else {}
            return decision

        # 1b. When the authorization pins the sealed duty / locker generation,
        # the custody terminal must hold that exact generation.  This keeps
        # the return tied to "this sealed duty and locker material" rather
        # than any later batch that happens to be mounted.
        generation_reasons: List[str] = []
        for kind, want_digest in (
            ("duty", body.get("duty_digest", "")),
            ("lockers", body.get("lockers_digest", "")),
        ):
            if not want_digest:
                continue
            if self.terminal.get_artifact(want_digest) is None:
                generation_reasons.append(f"authorization_{kind}_generation_missing")
        if generation_reasons:
            decision.reasons.extend(generation_reasons)
            decision.evidence = evidence.to_dict() if evidence else {}
            return decision

        # 2. Physical evidence must be present and its seals must agree.
        if evidence is None:
            decision.reasons.append("physical_evidence_missing")
            return decision
        decision.evidence = {
            "artifact_id": evidence.artifact_id,
            "digest": evidence.digest,
            "acceptance_no": evidence.acceptance_no,
            "item": evidence.item,
            "box_seal": evidence.box_seal,
            "field_seal": evidence.field_seal,
            "slip": evidence.slip,
            "return_id": evidence.return_id,
        }
        physical_reasons = []
        if evidence.return_id != return_id:
            physical_reasons.append("evidence_return_id_mismatch")
        if body.get("box_seal") and evidence.box_seal != body.get("box_seal"):
            physical_reasons.append("box_seal_mismatch")
        if body.get("field_seal") and evidence.field_seal != body.get("field_seal"):
            physical_reasons.append("field_seal_mismatch")
        if expected_acceptance_no and evidence.acceptance_no != expected_acceptance_no:
            physical_reasons.append("acceptance_no_mismatch")
        decision.physical_ok = not physical_reasons
        if physical_reasons:
            decision.reasons.extend(physical_reasons)
            return decision

        # 3. Anti-loss, multi-location returns additionally need a conclusion.
        # Any shortfall in the cross-location proof only ever tightens the
        # window to "dual witness"; it never opens the ordinary window.
        requires_att = bool(body.get("requires_attestation")) or body.get("policy") == POLICY_ANTI_LOSS and len(
            {v["location"] for v in votes_from_body(body) if v.get("location")}
        ) > 1
        if requires_att:
            conclusion = attestation
            if conclusion is None and attestation_receipts:
                try:
                    conclusion = self.attester.co_verify(
                        attestation_receipts,
                        now=now,
                        slip=body.get("slip", ""),
                        box_seal=body.get("box_seal", ""),
                        shift=body.get("shift", ""),
                        batch=body.get("batch", ""),
                        delegation_id=body.get("delegations", [{}])[0].get("delegation_id", "")
                        if body.get("delegations")
                        else "",
                        expected_return_id=return_id,
                    )
                except AttestationError as e:
                    decision.reasons.append(str(e))
                    decision.window = WINDOW_DUAL
                    return decision
            if conclusion is None:
                decision.reasons.append("attestation_required")
                decision.window = WINDOW_DUAL
                return decision
            try:
                check = AttestationAuthority.validate_conclusion(
                    conclusion,
                    authority=self.attester,
                    now=now,
                    slip=body.get("slip", ""),
                    box_seal=body.get("box_seal", ""),
                    shift=body.get("shift", ""),
                    batch=body.get("batch", ""),
                    delegation_id=body.get("delegations", [{}])[0].get("delegation_id", "")
                    if body.get("delegations")
                    else "",
                    expected_return_id=return_id,
                )
            except AttestationError as e:
                decision.reasons.append(str(e))
                decision.window = WINDOW_DUAL
                return decision
            decision.attestation = check
            decision.attestation_ok = True
            decision.window = WINDOW_NORMAL
            decision.reasons.append("attested_two_locations")
            return decision

        decision.window = WINDOW_NORMAL
        decision.reasons.append("witness_and_evidence_ok")
        return decision

    # --------------------------------------------------------------- handover
    def hand_over(
        self,
        return_id: str,
        *,
        now: Optional[str] = None,
        attested: bool = False,
        attestation: Optional[Dict[str, Any]] = None,
        attestation_receipts: Optional[Sequence[Dict[str, Any]]] = None,
        expected_acceptance_no: Optional[str] = None,
        claimant: str = "",
    ) -> Dict[str, Any]:
        """Perform a real local handover if the window permits it."""
        now = now or self.clock()
        decision = self.evaluate(
            return_id,
            now=now,
            attestation=attestation,
            attestation_receipts=attestation_receipts,
            expected_acceptance_no=expected_acceptance_no,
        )
        if decision.window != WINDOW_NORMAL:
            # Record a refusal so the audit shows why nothing moved, and keep
            # a ticket state so inventory can name the item still on the shelf.
            record = {
                "event": "handover_refused",
                "return_id": return_id,
                "time": now,
                "decision": decision.to_dict(),
                "claimant": claimant,
            }
            self._append_event(record)
            evidence = decision.evidence or {}
            self._state["tickets"][return_id] = {
                "return_id": return_id,
                "status": HANDOVER_RETAINED,
                "window": decision.window,
                "acceptance_no": evidence.get("acceptance_no", ""),
                "item": evidence.get("item", ""),
                "reasons": decision.reasons,
                "retained_at": now,
            }
            self._save()
            raise CustodyError(
                "handover refused: window=" + decision.window + "; reasons=" + ",".join(decision.reasons)
            )

        evidence = decision.evidence
        if not evidence:
            raise CustodyError("handover refused: no physical evidence")
        acceptance_no = evidence["acceptance_no"]
        record = {
            "event": "handover_released",
            "return_id": return_id,
            "acceptance_no": acceptance_no,
            "item": evidence["item"],
            "box_seal": evidence["box_seal"],
            "field_seal": evidence["field_seal"],
            "time": now,
            "claimant": claimant,
            "authorization_digest": decision.authorization.get("digest"),
            "attested": bool(decision.attestation_ok),
            "window": decision.window,
            "risk": decision.risk,
            "reasons": decision.reasons,
        }
        self._append_event(record)
        self._state["tickets"][return_id] = {
            "return_id": return_id,
            "status": HANDOVER_RELEASED,
            "acceptance_no": acceptance_no,
            "item": evidence["item"],
            "box_seal": evidence["box_seal"],
            "field_seal": evidence["field_seal"],
            "claimant": claimant,
            "released_at": now,
            "authorization_digest": decision.authorization.get("digest"),
            "attested": bool(decision.attestation_ok),
            "risk": decision.risk,
        }
        self._state["handovers"][acceptance_no] = {
            "return_id": return_id,
            "acceptance_no": acceptance_no,
            "item": evidence["item"],
            "claimant": claimant,
            "released_at": now,
        }
        self._save()
        return record

    def refuse_and_retain(
        self,
        return_id: str,
        *,
        reason: str,
        now: Optional[str] = None,
        acceptance_no: str = "",
        item: str = "",
    ) -> Dict[str, Any]:
        now = now or self.clock()
        record = {
            "event": "evidence_retained",
            "return_id": return_id,
            "acceptance_no": acceptance_no,
            "item": item,
            "reason": reason,
            "time": now,
        }
        self._append_event(record)
        self._state["tickets"][return_id] = {
            "return_id": return_id,
            "status": HANDOVER_RETAINED,
            "acceptance_no": acceptance_no,
            "item": item,
            "reason": reason,
            "retained_at": now,
        }
        self._save()
        return record

    # ------------------------------------------------------------- lookups
    def lookup_acceptance(self, acceptance_no: str) -> Optional[Dict[str, Any]]:
        """After reopening, the claimant checks what this acceptance number is."""
        rec = self._state.get("handovers", {}).get(acceptance_no)
        if rec is None:
            return None
        return dict(rec)

    def ticket(self, return_id: str) -> Optional[Dict[str, Any]]:
        rec = self._state.get("tickets", {}).get(return_id)
        return dict(rec) if rec else None

    def tickets(self) -> List[Dict[str, Any]]:
        return [dict(v) for _, v in sorted(self._state.get("tickets", {}).items())]

    def inventory(self) -> Dict[str, Any]:
        """Reconcile physical evidence versus authorizations versus handovers."""
        authorizations = self.authorization_records()
        auth_ids = set()
        for art in authorizations:
            auth_ids.add(parse_authorization(art).get("return_id"))
        evidence = self.evidence_records()
        evid_ids = {e.return_id for e in evidence}
        tickets = self._state.get("tickets", {})

        only_auth = sorted(a for a in auth_ids if a and a not in evid_ids)
        only_evidence = sorted(e for e in evid_ids if e and e not in auth_ids)
        pending = sorted(
            rid
            for rid in set(auth_ids) | evid_ids
            if rid and tickets.get(rid, {}).get("status") != HANDOVER_RELEASED
        )
        released = sorted(a for a, t in self._state.get("handovers", {}).items())

        return {
            "authorizations": sorted(a for a in auth_ids if a),
            "evidence": sorted(e for e in evid_ids if e),
            "released_acceptance_nos": released,
            "awaiting": pending,
            "authorization_without_evidence": only_auth,
            "evidence_without_authorization": only_evidence,
            "tickets": self.tickets(),
        }

    # -------------------------------------------------------------- risk
    @staticmethod
    def risk_level(policy: str, person_count: int, multi_location: bool) -> str:
        if policy == POLICY_ANTI_LOSS or multi_location or person_count < 2:
            return RISK_HIGH
        return RISK_LOW
