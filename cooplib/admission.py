"""Event participation-qualification and admission subsystem.

This layer sits *on top of* the long-term archive evidence chain and is kept
deliberately separate from it.  The flow is:

    evidence bundle  --(record clerk verifies)-->  limited qualification
      --(registration desk)-->  downloadable independent admission slip
      --(review board)-->  decision / ticket

Two routes preserve seat uniqueness, both of which leave *no* cross-event
stable registrant identifier in public traces:

  Route A
      The issuance side keeps a per-event internal ``participation_id``.  The
      review board deduplicates tickets by that id itself.  Because the id is
      derived from an event-scoped handle, two separate events never share it.

  Route B
      The review board receives no stable registrant id at all.  The trustee
      records post performs a one-time qualification occupancy at each formal
      admission and writes back a terminal state (``CLAIMED`` / ``ALREADY``);
      the board acts only on that write-back, so a lost receipt cannot be
      turned into a second seat.

Only event-scoped or random identifiers ever reach the committee.  Private
material (the participant seed, the event-scoped ``handle``) never leaves the
records post and is never written into a public bundle.
"""
from __future__ import annotations

import secrets
from typing import Any

from cooplib.common import PRIVATE, make_envelope, sha256_bytes

ROLE_KEYS = {
    "governance": "coop-governance-2026",
    "clerk": "record-clerk-2026",
    "desk": "registration-desk-2026",
    "board": "review-board-2026",
}

# Signed, data-driven description of who may sign which admission artifact
# type.  It is emitted into each bundle so the independent admission verifier
# does not have to hard-code role assignments.
EVENT_AUTHORITIES = {
    "record-clerk-2026": {
        "role": "event-record-clerk",
        "valid_from": "2026-01-01T00:00:00Z",
        "trust_not_after": None,
    },
    "registration-desk-2026": {
        "role": "event-registration-desk",
        "valid_from": "2026-01-01T00:00:00Z",
        "trust_not_after": None,
    },
    "review-board-2026": {
        "role": "event-review-board",
        "valid_from": "2026-01-01T00:00:00Z",
        "trust_not_after": None,
    },
    "coop-governance-2026": {
        "role": "event-governance",
        "valid_from": "2026-01-01T00:00:00Z",
        "trust_not_after": None,
    },
}

ARTIFACT_SIGNERS = {
    "event-policy": ["coop-governance-2026"],
    "admission-authority": ["coop-governance-2026"],
    "participation-qualification": ["record-clerk-2026"],
    "admission-slip": ["registration-desk-2026"],
    "decision": ["review-board-2026"],
    "occupancy-notice": ["registration-desk-2026"],
    "category-closure": ["coop-governance-2026"],
    "evidence-check": ["record-clerk-2026"],
    "qualification-refusal": ["record-clerk-2026"],
    "lost-receipt-appeal": ["registration-desk-2026"],
    "public-observation": ["coop-governance-2026"],
    "seat-ledger": ["record-clerk-2026"],
    "receiving-trace": ["record-clerk-2026"],
    "withdrawal": ["registration-desk-2026"],
    "withdrawal-refusal": ["registration-desk-2026"],
}


def authority_data() -> dict[str, Any]:
    return {
        "type": "admission-authority",
        "schema": "admission-authority/1",
        "authorities": EVENT_AUTHORITIES,
        "artifact_signers": ARTIFACT_SIGNERS,
    }

# Public qualification data may only carry these fields.  Anything else risks
# leaking another solicitation activity's participation record to the
# organizer, so the independent verifier rejects it.
ALLOWED_QUALIFICATION_KEYS = {
    "type", "schema", "event_id", "category", "manuscript_id", "edition",
    "manuscript_sha256", "scope", "evidence", "submitted_at", "participation_id",
}
ALLOWED_EVIDENCE_KEYS = {"verified", "verifier_exit", "evidence_bundle_sha256", "verified_at"}

# Keys that must never appear in a committee-visible artifact.
FORBIDDEN_PUBLIC_KEYS = {"handle", "participant_handle", "participant_seed", "seed"}


def key_path(key_id: str):
    return PRIVATE / "keys" / f"{key_id}.pem"


def sign(data: dict[str, Any], role: str) -> dict[str, Any]:
    kid = ROLE_KEYS[role]
    return make_envelope(data, kid, key_path(kid))


def participant_handle(seed: str, event_id: str) -> str:
    """Event-scoped pseudonym: same seed+event is stable, across events differs."""
    return "ph-" + sha256_bytes(f"{seed}|{event_id}".encode("utf-8"))[:32]


def participation_id(handle: str) -> str:
    """Route A per-event internal participation identifier (not cross-event)."""
    return "pid-" + sha256_bytes(f"{handle}|pid".encode("utf-8"))[:32]


def rand_ref(prefix: str) -> str:
    return f"{prefix}-" + secrets.token_hex(8)


def event_policy_data(event_id: str, title: str, categories: dict[str, dict[str, Any]],
                      deadline: str, generated_at: str) -> dict[str, Any]:
    return {
        "type": "event-policy",
        "schema": "admission-event-policy/1",
        "event_id": event_id,
        "title": title,
        "categories": {
            name: {"capacity": int(c["capacity"]), "open": bool(c.get("open", True))}
            for name, c in categories.items()
        },
        "registration_deadline": deadline,
        "rules": {
            "one_seat_per_registrant_per_exact_version": True,
            "reject_later_unwitnessed_edition": True,
            "closed_category_cannot_open_ticket": True,
            "cross_event_traces_carry_no_stable_registrant_id": True,
            "receipt_loss_duplicate_folds_to_single_seat": True,
            "withdrawal_only_before_ticket": True,
        },
        # Conditions under which a registrant may withdraw before a ticket is
        # opened.  After a decision is issued the seat is final.
        "withdrawable_conditions": [
            "before_decision_issued",
            "not_already_ticketed",
        ],
        "generated_at": generated_at,
    }


class SeatLedger:
    """In-memory (private) event seat ledger.

    It intentionally keeps the link between a participant ``handle`` and a
    seat only on the records-post side.  ``public_seats`` serialises the
    event-scoped / random view that is safe to hand to the committee.
    """

    def __init__(self, event_id: str, route: str, policy_data: dict[str, Any]):
        self.event_id = event_id
        self.route = route
        self.policy = policy_data
        self.seats: dict[tuple, dict[str, Any]] = {}
        self.by_reg: dict[str, dict[str, Any]] = {}
        self.by_seat: dict[str, dict[str, Any]] = {}
        self.decisions: dict[str, dict[str, Any]] = {}
        self.seat_to_decision: dict[str, str] = {}
        self.occupancy_log: list[dict[str, Any]] = []
        self.closure: dict[str, Any] | None = None
        self._seq = 0

    # ---- event rules -------------------------------------------------------
    def category_open(self, category: str) -> bool:
        if self.closure and self.closure.get("category") == category:
            return False
        return bool(self.policy["categories"].get(category, {}).get("open", False))

    def seats_in_category(self, category: str) -> int:
        return sum(1 for s in self.seats.values() if s["category"] == category)

    # ---- occupancy (records post side, idempotent) -------------------------
    def occupy(self, handle: str, digest: str, edition: str, manuscript_id: str,
               category: str, now: str) -> tuple[str, dict[str, Any] | None]:
        key = (handle, digest, category)
        if key in self.seats:
            seat = self.seats[key]
            self._log("occupy", "ALREADY", seat, now,
                      note="same registrant + exact version already occupies a seat")
            return "ALREADY", seat
        if not self.category_open(category):
            self._log("occupy", "CATEGORY_CLOSED", None, now)
            return "CATEGORY_CLOSED", None
        cap = int(self.policy["categories"].get(category, {}).get("capacity", 0))
        if self.seats_in_category(category) >= cap:
            self._log("occupy", "NO_CAPACITY", None, now)
            return "NO_CAPACITY", None
        seat = {
            "seat_ref": rand_ref("seat"),
            "registration_no": rand_ref("reg"),
            "event_id": self.event_id,
            "category": category,
            "manuscript_id": manuscript_id,
            "edition": edition,
            "manuscript_sha256": digest,
            "handle": handle,
            "status": "ADMITTED",
            "created_at": now,
            "decision_no": None,
        }
        if self.route == "A":
            seat["participation_id"] = participation_id(handle)
        self.seats[key] = seat
        self.by_seat[seat["seat_ref"]] = seat
        self.by_reg[seat["registration_no"]] = seat
        self._log("occupy", "CLAIMED", seat, now)
        return "CLAIMED", seat

    # ---- withdrawal (before a ticket exists) -------------------------------
    def withdraw(self, seat: dict[str, Any] | None, now: str,
                 reason: str = "registrant-withdrawal") -> tuple[str, dict[str, Any] | None]:
        """Retract an un-ticketed seat.  Once ticketed, withdrawal is refused.

        A withdrawn seat frees its capacity and is removed from the dedup key
        so the same registrant may register again before the deadline.
        """
        if seat is None:
            return "NO_SEAT", None
        if seat.get("decision_no"):
            self._log("withdraw", "REFUSED_TICKETED", seat, now)
            return "REFUSED_TICKETED", seat
        if seat.get("status") == "WITHDRAWN":
            self._log("withdraw", "ALREADY", seat, now)
            return "ALREADY", seat
        seat["status"] = "WITHDRAWN"
        seat["withdrawn_at"] = now
        seat["withdraw_reason"] = reason
        for key, s in list(self.seats.items()):
            if s is seat:
                del self.seats[key]
        self._log("withdraw", "WITHDRAWN", seat, now, reason=reason)
        return "WITHDRAWN", seat

    def withdrawal_is_allowed(self, seat: dict[str, Any] | None) -> bool:
        return seat is not None and not seat.get("decision_no")

    # ---- decision (review board side, idempotent) --------------------------
    def decide(self, seat: dict[str, Any] | None, now: str) -> tuple[str, dict[str, Any] | None]:
        if seat is None:
            return "NO_SEAT", None
        if not self.category_open(seat["category"]):
            self._log("decide", "REFUSED_CATEGORY_CLOSED", seat, now)
            return "CATEGORY_CLOSED", None
        existing = self.seat_to_decision.get(seat["seat_ref"])
        if existing:
            self._log("decide", "ALREADY", seat, now, decision_no=existing)
            return "ALREADY", self.decisions[existing]
        seq = len(self.decisions) + 1
        year = self.event_id.rsplit("-", 1)[-1]
        decision_no = f"REV-{year}-{seq:04d}"
        decision = {
            "type": "decision",
            "schema": "admission-decision/1",
            "decision_no": decision_no,
            "event_id": self.event_id,
            "seat_ref": seat["seat_ref"],
            "registration_no": seat["registration_no"],
            "category": seat["category"],
            "manuscript_sha256": seat["manuscript_sha256"],
            "issued_at": now,
            "category_open_at_issue": True,
        }
        if self.route == "A":
            decision["participation_id"] = seat.get("participation_id")
        self.decisions[decision_no] = decision
        self.seat_to_decision[seat["seat_ref"]] = decision_no
        seat["decision_no"] = decision_no
        seat["status"] = "TICKETED"
        self._log("decide", "ISSUED", seat, now, decision_no=decision_no)
        return "ISSUED", decision

    # ---- ticket-acceptance / occupancy break handling ----------------------
    # Route B needs an explicit seam: the review board must not open a ticket
    # merely because it accepted the intent; it acts on the occupancy write-back
    # terminal.  These helpers model the in-flight window so the scenario can
    # prove a crash/lost-receipt between the two does not create a second seat.
    def accept_intent(self, seat: dict[str, Any] | None, now: str) -> None:
        self._log("ticket-accept", "PENDING_OCCUPANCY", seat, now)

    def interrupt_writeback(self, seat: dict[str, Any] | None, now: str,
                            reason: str = "lost-receipt-between-acceptance-and-occupancy") -> None:
        self._log("writeback-interrupt", "INTERRUPTED", seat, now, reason=reason)

    def complete_occupancy(self, seat: dict[str, Any] | None, now: str,
                           result: str | None = None) -> None:
        resolved = result or (seat or {}).get("status", "CLAIMED")
        self._log("occupancy-complete", resolved, seat, now)

    # ---- closure -----------------------------------------------------------
    def close_category(self, category: str, now: str) -> dict[str, Any]:
        self.closure = {
            "type": "category-closure",
            "event_id": self.event_id,
            "category": category,
            "status": "closed",
            "closed_at": now,
            "effective_at": now,
            "statement": "This event stops accepting this category; no ticket may be opened.",
        }
        return self.closure

    # ---- lookups / public views -------------------------------------------
    def lookup(self, registration_no: str) -> dict[str, Any] | None:
        return self.by_reg.get(registration_no)

    def public_seats(self) -> list[dict[str, Any]]:
        out = []
        for s in self.seats.values():
            p = {
                "seat_ref": s["seat_ref"],
                "registration_no": s["registration_no"],
                "event_id": s["event_id"],
                "category": s["category"],
                "manuscript_sha256": s["manuscript_sha256"],
                "edition": s["edition"],
                "status": s["status"],
                "decision_no": s["decision_no"],
                "withdrawable": not bool(s.get("decision_no")),
            }
            if self.route == "A":
                p["participation_id"] = s["participation_id"]
            out.append(p)
        return out

    def public_decisions(self) -> list[dict[str, Any]]:
        return list(self.decisions.values())

    def public_index(self) -> dict[str, Any]:
        if self.route == "A":
            entries = [{
                "participation_id": s["participation_id"],
                "seat_ref": s["seat_ref"],
                "registration_no": s["registration_no"],
                "decision_no": s["decision_no"],
                "manuscript_sha256": s["manuscript_sha256"],
                "category": s["category"],
            } for s in self.seats.values()]
            return {
                "type": "participation-index",
                "schema": "admission-index/1",
                "event_id": self.event_id,
                "route": "A",
                "entries": entries,
            }
        entries = [{
            "seat_ref": s["seat_ref"],
            "registration_no": s["registration_no"],
            "terminal": "ALREADY" if s.get("decision_no") else "CLAIMED",
            "decision_no": s["decision_no"],
            "manuscript_sha256": s["manuscript_sha256"],
            "category": s["category"],
        } for s in self.seats.values()]
        return {
            "type": "occupancy-writeback",
            "schema": "admission-index/1",
            "event_id": self.event_id,
            "route": "B",
            "entries": entries,
        }

    def _log(self, action: str, result: str, seat: dict[str, Any] | None,
             now: str, **extra: Any) -> None:
        self._seq += 1
        entry: dict[str, Any] = {"seq": self._seq, "action": action,
                                 "result": result, "at": now}
        if seat:
            entry["seat_ref"] = seat["seat_ref"]
            entry["registration_no"] = seat["registration_no"]
        entry.update(extra)
        self.occupancy_log.append(entry)


def qualification_data(event_id: str, category: str, manuscript_id: str, edition: str,
                       digest: str, evidence_summary: dict[str, Any],
                       route: str, handle: str, submitted_at: str) -> dict[str, Any]:
    """The committee-visible limited qualification.

    ``handle`` is used only to derive Route A's ``participation_id``; the raw
    handle is never placed in the returned dictionary.
    """
    data: dict[str, Any] = {
        "type": "participation-qualification",
        "schema": "admission-qualification/1",
        "event_id": event_id,
        "category": category,
        "manuscript_id": manuscript_id,
        "edition": edition,
        "manuscript_sha256": digest,
        "scope": "single-event",
        "evidence": evidence_summary,
        "submitted_at": submitted_at,
    }
    if route == "A":
        data["participation_id"] = participation_id(handle)
    return data


def slip_data(event_id: str, category: str, registration_no: str, seat_ref: str,
              digest: str, edition: str, qualification_sha256: str,
              issued_at: str, route: str, participation_id_value: str | None = None,
              reissued: bool = False, reason: str | None = None) -> dict[str, Any]:
    data: dict[str, Any] = {
        "type": "admission-slip",
        "schema": "admission-slip/1",
        "event_id": event_id,
        "category": category,
        "registration_no": registration_no,
        "seat_ref": seat_ref,
        "manuscript_sha256": digest,
        "edition": edition,
        "qualification_sha256": qualification_sha256,
        "issued_at": issued_at,
        "downloadable": True,
        "route": route,
    }
    if route == "A" and participation_id_value:
        data["participation_id"] = participation_id_value
    if reissued:
        data["reissued"] = True
        data["reissue_reason"] = reason or "lost-admission-record-appeal"
    return data
