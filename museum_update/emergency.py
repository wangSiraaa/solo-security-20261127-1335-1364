"""Emergency dispatch for interrupted front-hall / back-office services.

The module layers an *emergency window* on top of the terminal-update
controller state.  Three roles are kept strictly apart:

``maintenance`` (维护台)
    Collects each service's availability from real boot receipts and actual
    field-ticket issuing, and mints **emergency vouchers** (应急凭件) whose
    cause can be traced back to a receipt, an outage observation or an
    explicitly failed order.

``eligibility`` (资格岗)
    The only role allowed to read a person's identity, special-protection note
    and valid *old* vouchers.  Verifies originals, issues **de-identified rank
    proofs** (ordering conditions only, no name, no reason) to dispatch, and
    handles per-person appeals.

``dispatch`` (调度台)
    Sees opaque appointment tokens plus the ordering conditions it needs.  It
    manages qualified delegates, reception capacity and the applicant's
    original delegation, consumes vouchers to appoint / transfer a single
    ticket / suspend, and lets delegates complete acceptance at temporary
    terminals.  It never receives the confidential list.

A single correction institution is offered::

    CORRECTION_INSTITUTION = "original-appointment-reconciliation"
    （原件对位制）

When a dispatch was wrong, the true commitment to the original rank is
recovered *only* when the affected party brings their original appointment to
the eligibility desk.  Eligibility re-derives the committed rank from the
controlled accountability ledger and mints a fresh de-identified token.  There
is deliberately no second regime in which dispatch is handed the list and can
claim it cannot see whose appointment it is.

All state lives under ``state["emergency"]`` and is written through the same
durable ``Store`` as the controller.
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, Iterable, List, Optional

from .security import sign_payload, verify_signature
from .store import Store, add_event

CORRECTION_INSTITUTION = "original-appointment-reconciliation"

# Material classes carried by an emergency voucher.  The scope string a
# delegate must hold to receive a class is the class itself.
MATERIAL_PUBLIC = "public-service"
MATERIAL_FAULT = "fault-archive"
MATERIAL_PRIVATE = "private-orders"

# Evidence that may be shown in the strictly authorised review room, versus
# evidence that must never reach a temporary delegate point.
EVIDENCE_REVIEW_ROOM_ONLY = (
    "name",
    "special_protection",
    "original_voucher_id",
    "precedence_reason",
    "appeal_statement",
)
EVIDENCE_NEVER_AT_TEMPORARY_POINT = (
    "name",
    "special_protection",
    "original_voucher_id",
    "precedence_reason",
    "appeal_statement",
    "private_order_contents",
)
EVIDENCE_TEMPORARY_POINT_ALLOWED = (
    "public_number",
    "proof_id",
    "ordering",
    "service",
    "material_class",
    "ticket_rank",
)

_FAILED_ORDER_STATUSES = {
    "rejected",
    "trial_failed_disabled",
    "trial_failed_rolled_back",
}


# --------------------------------------------------------------------------- #
# State helpers
# --------------------------------------------------------------------------- #
def _e(state: Dict[str, Any]) -> Dict[str, Any]:
    return state.setdefault(
        "emergency",
        {
            "next": {},
            "services": {},
            "field_tickets": [],
            "observations": [],
            "acceptance_certificates": [],
            "vouchers": {},
            "minted": [],
            "eligibility": {"records": {}, "proofs": {}},
            "dispatch": {"delegates": {}, "entries": {}, "slots_total": 0},
            "ledger": [],
            "appeals": [],
            "temporary_acceptances": [],
            "system_key": secrets.token_hex(32),
        },
    )


def _system_key(state: Dict[str, Any]) -> str:
    return _e(state)["system_key"]


def _next(state: Dict[str, Any], kind: str, prefix: str, width: int = 4) -> str:
    counters = _e(state).setdefault("next", {})
    n = int(counters.get(kind, 0)) + 1
    counters[kind] = n
    return f"{prefix}-{n:0{width}d}"


def _save(store: Store, state: Dict[str, Any]) -> None:
    store.save(state)


def _ledger(
    store: Store,
    state: Dict[str, Any],
    *,
    event: str,
    subject_token: Optional[str] = None,
    public_number: Optional[str] = None,
    delegate_id: Optional[str] = None,
    service: Optional[str] = None,
    detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Append a signed, controlled accountability record.

    The ledger keeps the *real* issuance relationship (token, public number,
    and, where known, the holder's name).  It is read only by eligibility and
    audit — never by dispatch.
    """
    rec = _rec_for(state, subject_token) if subject_token else None
    record = {
        "ledger_id": _next(state, "ledger", "LG", width=5),
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "event": event,
        "subject_token": subject_token,
        "public_number": public_number or (rec or {}).get("public_number"),
        "holder_name": (rec or {}).get("name"),
        "original_voucher_id": (rec or {}).get("original_voucher_id"),
        "ticket_rank": (rec or {}).get("ticket_rank"),
        "precedence": (rec or {}).get("precedence"),
        "delegate_id": delegate_id,
        "service": service,
        "institution": CORRECTION_INSTITUTION,
        "detail": detail or {},
    }
    record["signature"] = sign_payload(_system_key(state), record)
    _e(state)["ledger"].append(record)
    return record


def _rec_for(state: Dict[str, Any], token: str) -> Optional[Dict[str, Any]]:
    return _e(state)["eligibility"]["records"].get(token)


def _entry_for(state: Dict[str, Any], token: str) -> Optional[Dict[str, Any]]:
    return _e(state)["dispatch"]["entries"].get(token)


# --------------------------------------------------------------------------- #
# Maintenance desk: availability, field tickets, vouchers
# --------------------------------------------------------------------------- #
def record_field_ticket(
    store: Store,
    state: Dict[str, Any],
    *,
    ticket_id: str,
    service: str,
    result: str,
    operator: str = "backoffice",
    note: str = "",
) -> Dict[str, Any]:
    """Record an actual back-office ticket-issuing attempt."""
    if result not in ("pass", "fail"):
        raise ValueError("现场办券结果只能是 pass 或 fail")
    ticket = {
        "ticket_id": ticket_id,
        "service": service,
        "result": result,
        "operator": operator,
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "note": note,
    }
    _e(state)["field_tickets"].append(ticket)
    add_event(
        store,
        state,
        "field_ticket",
        f"现场办券 {ticket_id} / {service}: {result}",
        ticket_id=ticket_id,
        service=service,
        result=result,
    )
    store.save(state)
    return ticket


def collect_availability(state: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    """Collect per-service availability from real boot receipts and tickets.

    Front-hall services are keyed ``frontdesk:<machine>`` and derive from the
    machine's *last actual boot*.  Back-office services derive from recorded
    field tickets.  An explicitly failed attempt marks the service interrupted
    with a traceable cause.
    """
    services: Dict[str, Dict[str, Any]] = {}
    for mid, machine in state.get("machines", {}).items():
        last = machine.get("last_boot") or {}
        receipts = machine.get("receipts", [])
        cause = None
        available: Optional[bool]
        if not last:
            available = None
        elif last.get("result") == "pass":
            available = True
        else:
            available = False
            matching = [r for r in receipts if r.get("receipt_id") == last.get("receipt_id")]
            cause = {
                "kind": "service_interrupted",
                "service": f"frontdesk:{mid}",
                "result": last.get("result"),
                "receipt_id": last.get("receipt_id"),
                "machine": mid,
            }
        services[f"frontdesk:{mid}"] = {
            "service": f"frontdesk:{mid}",
            "available": available,
            "last_boot": last or None,
            "cause": cause,
        }

    by_service: Dict[str, List[Dict[str, Any]]] = {}
    for ticket in _e(state).get("field_tickets", []):
        by_service.setdefault(ticket["service"], []).append(ticket)
    for service, tickets in by_service.items():
        tickets.sort(key=lambda t: (t["shift"], t["ticket_id"]))
        last = tickets[-1]
        cause = None
        available = True
        if last["result"] == "fail":
            available = False
            cause = {
                "kind": "service_interrupted",
                "service": service,
                "result": "fail",
                "field_ticket_id": last["ticket_id"],
            }
        entry = services.setdefault(
            service, {"service": service, "available": None, "cause": None}
        )
        entry["available"] = available
        entry["last_field_ticket"] = last
        entry["cause"] = cause
    _e(state)["services"] = services
    return services


def _voucher_signature(state: Dict[str, Any], body: Dict[str, Any]) -> str:
    return sign_payload(_system_key(state), body)


def mint_emergency_voucher(
    store: Store,
    state: Dict[str, Any],
    *,
    cause_kind: str,
    service: str,
    evidence: Dict[str, Any],
    material_class: str = MATERIAL_PUBLIC,
    subject_token: Optional[str] = None,
    traceable: bool = True,
) -> Dict[str, Any]:
    """Mint a voucher for a proven interruption or an explicit failure."""
    voucher_id = _next(state, "voucher", "EV")
    body = {
        "voucher_id": voucher_id,
        "cause": {
            "kind": cause_kind,
            "service": service,
            "evidence": evidence,
            "traceable": bool(traceable),
        },
        "material_class": material_class,
        "subject_token": subject_token,
        "status": "issued",
        "issued_shift": int(state.get("clock", {}).get("shift", 0)),
    }
    body["signature"] = _voucher_signature(state, body)
    _e(state)["vouchers"][voucher_id] = body
    add_event(
        store,
        state,
        "emergency_voucher",
        f"应急凭件 {voucher_id}: {cause_kind} / {service}（成因可查）",
        voucher_id=voucher_id,
        cause_kind=cause_kind,
        service=service,
    )
    store.save(state)
    return body


def mint_vouchers_from_failures(store: Store, state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Idempotently mint vouchers for every interrupted service and failed order."""
    availability = collect_availability(state)
    minted = _e(state)["minted"]
    seen = {m["key"] for m in minted}
    created: List[Dict[str, Any]] = []

    for service, info in availability.items():
        if info.get("available") is False and info.get("cause"):
            cause = info["cause"]
            if cause.get("receipt_id"):
                key = f"receipt:{cause['receipt_id']}"
                evidence = {"receipt_id": cause["receipt_id"], "machine": cause.get("machine")}
            else:
                key = f"fieldticket:{cause.get('field_ticket_id')}"
                evidence = {"field_ticket_id": cause.get("field_ticket_id")}
            if key in seen:
                continue
            voucher = mint_emergency_voucher(
                store,
                state,
                cause_kind="service_interrupted",
                service=service,
                evidence=evidence,
                material_class=MATERIAL_FAULT,
            )
            minted.append({"key": key, "voucher_id": voucher["voucher_id"]})
            seen.add(key)
            created.append(voucher)

    for order_id, order in state.get("orders", {}).items():
        if order.get("status") in _FAILED_ORDER_STATUSES:
            key = f"order:{order_id}"
            if key in seen:
                continue
            material = MATERIAL_PRIVATE if order.get("contains_private") else MATERIAL_FAULT
            voucher = mint_emergency_voucher(
                store,
                state,
                cause_kind="order_failed",
                service=order.get("service", "backoffice"),
                evidence={"order_id": order_id, "status": order.get("status")},
                material_class=material,
            )
            minted.append({"key": key, "voucher_id": voucher["voucher_id"]})
            seen.add(key)
            created.append(voucher)

    _e(state)["minted"] = minted
    store.save(state)
    return created


# --------------------------------------------------------------------------- #
# Observation device: outage detection and real retries
# --------------------------------------------------------------------------- #
def record_observation(
    store: Store,
    state: Dict[str, Any],
    *,
    service: str,
    kind: str,
    token: Optional[str] = None,
    machine: Optional[str] = None,
    consecutive_failures: int = 0,
    detail: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """One device records both front-hall downtime and real attendee retries."""
    if kind not in ("outage", "retry"):
        raise ValueError("观测类型只能是 outage 或 retry")
    obs = {
        "observation_id": _next(state, "observation", "OB"),
        "service": service,
        "kind": kind,
        "token": token,
        "machine": machine,
        "consecutive_failures": int(consecutive_failures),
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "detail": detail or {},
    }
    if kind == "outage" and consecutive_failures >= 2:
        obs["outage_confirmed"] = True
    else:
        obs["outage_confirmed"] = False
    _e(state)["observations"].append(obs)
    add_event(
        store,
        state,
        "observation",
        f"观测 {obs['observation_id']}: {kind} / {service}",
        observation_id=obs["observation_id"],
        observation_kind=kind,
        service=service,
    )
    store.save(state)
    return obs


def record_retry(
    store: Store,
    state: Dict[str, Any],
    *,
    observation_id: str,
    token: str,
) -> Dict[str, Any]:
    """Record a real retry by an attendee against a specific observation."""
    obs = next(
        (o for o in _e(state)["observations"] if o["observation_id"] == observation_id),
        None,
    )
    retry = {
        "observation_id": observation_id,
        "token": token,
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "service": (obs or {}).get("service"),
        "accepted": False,
    }
    _e(state)["observations"].append(
        {"observation_id": _next(state, "observation", "OB"), "kind": "retry_record", **retry}
    )
    store.save(state)
    return retry


def issue_acceptance_certificate(
    store: Store,
    state: Dict[str, Any],
    *,
    service: str,
    token: Optional[str] = None,
    field_ticket_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Issue an acceptance certificate (受理证) for a service that accepted work."""
    cert = {
        "certificate_id": _next(state, "cert", "AC"),
        "service": service,
        "token": token,
        "field_ticket_id": field_ticket_id,
        "shift": int(state.get("clock", {}).get("shift", 0)),
    }
    _e(state)["acceptance_certificates"].append(cert)
    store.save(state)
    return cert


# --------------------------------------------------------------------------- #
# Eligibility desk (资格岗) — identities, originals, rank proofs, appeals
# --------------------------------------------------------------------------- #
def register_appointment(
    store: Store,
    state: Dict[str, Any],
    *,
    appointment_id: str,
    name: Optional[str],
    ticket_rank: int,
    service: str = "backoffice",
    precedence: int = 1,
    precedence_reason: str = "",
    special_protection: bool = False,
    original_voucher_id: Optional[str] = None,
    old_vouchers: Optional[Iterable[str]] = None,
    delegation: Optional[Dict[str, Any]] = None,
    failure: Optional[Dict[str, Any]] = None,
    unknown: bool = False,
    subject_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Register an appointment with the eligibility desk.

    Confidential fields (name, special protection, precedence reason, old
    vouchers) live only in ``eligibility.records``.  The public acceptance
    number is all a subject can see about their own booking during a fault
    window.
    """
    token = subject_token or secrets.token_hex(8)
    if token in _e(state)["eligibility"]["records"]:
        raise ValueError(f"已存在的受理 token: {token}")
    public_number = appointment_id or _next(state, "appointment", "AP")
    record = {
        "token": token,
        "appointment_id": public_number,
        "public_number": public_number,
        "name": name,
        "service": service,
        "ticket_rank": int(ticket_rank),
        "precedence": int(precedence),
        "precedence_reason": precedence_reason,
        "special_protection": bool(special_protection),
        "original_voucher_id": original_voucher_id,
        "old_vouchers": list(old_vouchers or []),
        "delegation": delegation or {"complete": False, "scope": []},
        "failure": failure or {"kind": None, "has_acceptance_cert": False},
        "unknown": bool(unknown),
        "status": "waiting",
        "assigned_delegate": None,
    }
    _e(state)["eligibility"]["records"][token] = record
    _ledger(store, state, event="registered", subject_token=token)
    store.save(state)
    return record


def old_vouchers(state: Dict[str, Any], token: str) -> List[str]:
    """Eligibility can already look up each person's valid old vouchers."""
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    return list(rec.get("old_vouchers", []))


def issue_rank_proof(
    store: Store, state: Dict[str, Any], *, token: str
) -> Dict[str, Any]:
    """Mint a de-identified, independently verifiable ordering proof.

    The proof carries the ordering conditions (numeric precedence + ticket
    rank) and an opaque token.  It never carries the name, the special
    protection note, or the reason precedence differs.  Dispatch can prove the
    ordering without learning *why*.
    """
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    proof_id = _next(state, "proof", "PR")
    proof = {
        "proof_id": proof_id,
        "subject_token": token,
        "ordering": {
            "precedence": rec["precedence"],
            "ticket_rank": rec["ticket_rank"],
        },
        "service": rec["service"],
        "material_class": _material_for_record(rec),
    }
    proof["signature"] = sign_payload(_system_key(state), proof)
    _e(state)["eligibility"]["proofs"][proof_id] = proof

    entry = _e(state)["dispatch"]["entries"].setdefault(
        token,
        {"subject_token": token, "status": "waiting", "service": rec["service"]},
    )
    entry.update(
        {
            "proof_id": proof_id,
            "ordering": dict(proof["ordering"]),
            "material_class": proof["material_class"],
        }
    )
    rec["status"] = "proof_issued"
    _ledger(store, state, event="proof_issued", subject_token=token, detail={"proof_id": proof_id})
    store.save(state)
    return proof


def verify_rank_proof(state: Dict[str, Any], proof: Dict[str, Any]) -> bool:
    """Independently verify a rank proof using only the proof and public key.

    No eligibility record is consulted, so dispatch can verify without the
    confidential list.
    """
    return verify_signature(_system_key(state), proof)


def _material_for_record(rec: Dict[str, Any]) -> str:
    delegation = rec.get("delegation") or {}
    if MATERIAL_PRIVATE in (delegation.get("scope") or []):
        return MATERIAL_PRIVATE
    if rec.get("failure", {}).get("kind"):
        return MATERIAL_FAULT
    return MATERIAL_PUBLIC


def public_rank_table(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Public ordering table.  Special-protection bookings do not appear."""
    rows: List[Dict[str, Any]] = []
    for token, rec in _e(state)["eligibility"]["records"].items():
        if rec.get("special_protection"):
            continue
        rows.append(
            {
                "public_number": rec["public_number"],
                "ticket_rank": rec["ticket_rank"],
                "precedence": rec["precedence"],
                "service": rec["service"],
            }
        )
    rows.sort(key=lambda r: (r["precedence"], r["ticket_rank"]))
    return rows


def subject_view(state: Dict[str, Any], token: str) -> Dict[str, Any]:
    """What a subject may see during a fault window: only their own number."""
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    return {
        "public_number": rec["public_number"],
        "service": rec["service"],
        "status": rec["status"],
    }


def evaluate_delegate_eligibility(state: Dict[str, Any], token: str) -> Dict[str, Any]:
    """Decide whether a failed booking may be sent to a delegate point.

    The rule the brief asks for: a booking becomes delegate-eligible when its
    failure observation is *whole-machine-down* **and** there is no
    corresponding acceptance certificate.  An existing acceptance certificate
    means the service already accepted the work, so it is not eligible.
    """
    rec = _rec_for(state, token)
    if not rec:
        return {"token": token, "eligible": False, "reason": "unknown"}
    failure = rec.get("failure") or {}
    kind = failure.get("kind")
    has_cert = bool(failure.get("has_acceptance_cert"))
    # Also honour certificates recorded by the observation device itself.
    for cert in _e(state)["acceptance_certificates"]:
        if cert.get("token") == token:
            has_cert = True
    eligible = kind == "whole_machine_down" and not has_cert
    reason = "eligible:whole-machine-down-no-certificate" if eligible else (
        "service-accepted-with-certificate" if has_cert else "failure-not-whole-machine-down"
    )
    return {
        "token": token,
        "eligible": eligible,
        "reason": reason,
        "observation_id": failure.get("observation_id"),
        "has_acceptance_certificate": has_cert,
    }


def set_failure_observation(
    store: Store,
    state: Dict[str, Any],
    *,
    token: str,
    kind: str,
    observation_id: Optional[str] = None,
    has_acceptance_cert: Optional[bool] = None,
) -> Dict[str, Any]:
    """Update the failure observation for a booking.

    Used to demonstrate that *only* changing the observation to
    whole-machine-down-without-certificate changes delegate eligibility.
    """
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    failure = dict(rec.get("failure") or {})
    failure["kind"] = kind
    if observation_id is not None:
        failure["observation_id"] = observation_id
    if has_acceptance_cert is not None:
        failure["has_acceptance_cert"] = bool(has_acceptance_cert)
    rec["failure"] = failure
    store.save(state)
    return failure


def appeal(
    store: Store,
    state: Dict[str, Any],
    *,
    token: str,
    brought_original: bool,
    by_token: Optional[str] = None,
    statement: str = "",
) -> Dict[str, Any]:
    """Handle a per-person appeal at the eligibility desk.

    A person can only reattach to the original rank commitment if they bring
    their original appointment.  Without it, eligibility refuses to name the
    holder and keeps the item pending evidence.
    """
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    appeal_id = _next(state, "appeal", "APL")
    if brought_original:
        outcome = "accepted-for-reconciliation"
        rec["status"] = "appeal_evidence_received"
    else:
        outcome = "refused-to-name-pending-evidence"
        rec["status"] = "pending_evidence"
    record = {
        "appeal_id": appeal_id,
        "token": token,
        "by_token": by_token,
        "brought_original": bool(brought_original),
        "outcome": outcome,
        "statement": statement,
        "shift": int(state.get("clock", {}).get("shift", 0)),
    }
    _e(state)["appeals"].append(record)
    _ledger(
        store,
        state,
        event="appeal",
        subject_token=token,
        detail={"appeal_id": appeal_id, "outcome": outcome, "brought_original": bool(brought_original)},
    )
    store.save(state)
    return record


# --------------------------------------------------------------------------- #
# Dispatch desk (调度台) — delegates, capacity, appoint/transfer/suspend
# --------------------------------------------------------------------------- #
def add_delegate(
    store: Store,
    state: Dict[str, Any],
    *,
    delegate_id: str,
    capacity: int,
    accepts: Iterable[str],
    scope: Iterable[str],
    qualified: bool = True,
) -> Dict[str, Any]:
    """Register a compliant delegate with capacity, accepted classes and scope."""
    delegate = {
        "delegate_id": delegate_id,
        "qualified": bool(qualified),
        "capacity": int(capacity),
        "used": 0,
        "accepts": list(accepts),
        "scope": list(scope),
    }
    _e(state)["dispatch"]["delegates"][delegate_id] = delegate
    _e(state)["dispatch"]["slots_total"] = sum(
        d["capacity"] for d in _e(state)["dispatch"]["delegates"].values()
    )
    store.save(state)
    return delegate


def _delegate_can_accept(
    delegate: Dict[str, Any], material_class: str, required_scope: Iterable[str]
) -> tuple[bool, Optional[str]]:
    if not delegate.get("qualified"):
        return False, "delegate-not-qualified"
    if material_class not in delegate.get("accepts", []):
        return False, "delegate-does-not-accept-this-material"
    if delegate.get("used", 0) >= delegate.get("capacity", 0):
        return False, "no-capacity"
    missing = [s for s in required_scope if s not in delegate.get("scope", [])]
    if missing:
        return False, f"delegate-scope-missing:{','.join(missing)}"
    return True, None


def _voucher_required_scope(voucher: Dict[str, Any]) -> List[str]:
    material = voucher.get("material_class")
    return [material] if material else []


def appoint(
    store: Store,
    state: Dict[str, Any],
    *,
    voucher_id: str,
    proof: Dict[str, Any],
    delegate_id: str,
    by: str = "dispatcher",
) -> Dict[str, Any]:
    """Consume a voucher and appoint a booking to a delegate.

    Dispatch uses only the de-identified proof (ordering) and the voucher
    (material class / traceable cause).  It never reads the holder's identity.
    """
    voucher = _e(state)["vouchers"].get(voucher_id)
    if not voucher or voucher.get("status") != "issued":
        return {"status": "refused", "reason": "voucher-not-issued"}
    if not verify_rank_proof(state, proof):
        return {"status": "refused", "reason": "invalid-rank-proof"}
    delegate = _e(state)["dispatch"]["delegates"].get(delegate_id)
    if not delegate:
        return {"status": "refused", "reason": "unknown-delegate"}
    ok, why = _delegate_can_accept(
        delegate, voucher["material_class"], _voucher_required_scope(voucher)
    )
    if not ok:
        return {"status": "refused", "reason": why}

    token = proof["subject_token"]
    entry = _e(state)["dispatch"]["entries"].setdefault(
        token, {"subject_token": token}
    )
    entry.update(
        {
            "proof_id": proof["proof_id"],
            "ordering": dict(proof["ordering"]),
            "material_class": voucher["material_class"],
            "delegate_id": delegate_id,
            "voucher_id": voucher_id,
            "status": "scheduled",
            "service": voucher["cause"]["service"],
        }
    )
    delegate["used"] = int(delegate["used"]) + 1
    voucher["status"] = "consumed"
    voucher["consumed_by"] = delegate_id
    rec = _rec_for(state, token)
    if rec:
        rec["status"] = "scheduled"
        rec["assigned_delegate"] = delegate_id
    _ledger(
        store,
        state,
        event="appointed",
        subject_token=token,
        delegate_id=delegate_id,
        service=voucher["cause"]["service"],
        detail={"voucher_id": voucher_id, "proof_id": proof["proof_id"], "by": by},
    )
    store.save(state)
    return {
        "status": "scheduled",
        "token": token,
        "delegate_id": delegate_id,
        "ordering": entry["ordering"],
    }


def transfer(
    store: Store,
    state: Dict[str, Any],
    *,
    token: str,
    delegate_id: str,
    by: str = "dispatcher",
) -> Dict[str, Any]:
    """Transfer a single ticket to another delegate.

    Refuses when the target delegate does not accept this material class or
    lacks the required scope — even if it still has free capacity.
    """
    entry = _entry_for(state, token)
    if not entry or entry.get("status") not in ("scheduled", "transferred"):
        return {"status": "refused", "reason": "no-active-appointment"}
    target = _e(state)["dispatch"]["delegates"].get(delegate_id)
    if not target:
        return {"status": "refused", "reason": "unknown-delegate"}
    material = entry.get("material_class", MATERIAL_PUBLIC)
    ok, why = _delegate_can_accept(target, material, [material])
    if not ok:
        return {"status": "refused", "reason": why}

    previous = entry.get("delegate_id")
    if previous and previous in _e(state)["dispatch"]["delegates"]:
        prev = _e(state)["dispatch"]["delegates"][previous]
        prev["used"] = max(0, int(prev["used"]) - 1)
    target["used"] = int(target["used"]) + 1
    entry["delegate_id"] = delegate_id
    entry["status"] = "transferred"
    rec = _rec_for(state, token)
    if rec:
        rec["status"] = "transferred"
        rec["assigned_delegate"] = delegate_id
    _ledger(
        store,
        state,
        event="transferred",
        subject_token=token,
        delegate_id=delegate_id,
        service=entry.get("service"),
        detail={"from": previous, "by": by},
    )
    store.save(state)
    return {"status": "transferred", "token": token, "delegate_id": delegate_id, "from": previous}


def suspend(
    store: Store,
    state: Dict[str, Any],
    *,
    token: str,
    reason: str,
    by: str = "dispatcher",
) -> Dict[str, Any]:
    """Suspend a booking's dispatch without exposing identity to dispatch."""
    entry = _entry_for(state, token)
    if not entry:
        return {"status": "refused", "reason": "unknown-token"}
    entry["status"] = "suspended"
    entry["suspend_reason"] = reason
    rec = _rec_for(state, token)
    if rec:
        rec["status"] = "suspended"
    _ledger(
        store,
        state,
        event="suspended",
        subject_token=token,
        delegate_id=entry.get("delegate_id"),
        detail={"reason": reason, "by": by},
    )
    store.save(state)
    return {"status": "suspended", "token": token, "reason": reason}


def complete_at_temporary_terminal(
    store: Store,
    state: Dict[str, Any],
    *,
    delegate_id: str,
    token: str,
    service: str,
    ticket_no: Optional[str] = None,
    by: str = "delegate",
) -> Dict[str, Any]:
    """Record a delegate actually completing acceptance at a temporary terminal."""
    delegate = _e(state)["dispatch"]["delegates"].get(delegate_id)
    entry = _entry_for(state, token)
    if not delegate or not delegate.get("qualified"):
        return {"status": "refused", "reason": "delegate-not-qualified"}
    if not entry or entry.get("delegate_id") != delegate_id:
        return {"status": "refused", "reason": "not-assigned-to-this-delegate"}
    acceptance = {
        "acceptance_id": _next(state, "acceptance", "TA"),
        "delegate_id": delegate_id,
        "token": token,
        "service": service,
        "ticket_no": ticket_no or entry.get("voucher_id") or token,
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "by": by,
    }
    _e(state)["temporary_acceptances"].append(acceptance)
    entry["status"] = "completed"
    entry["completed_service"] = service
    rec = _rec_for(state, token)
    if rec:
        rec["status"] = "completed"
    _ledger(
        store,
        state,
        event="completed",
        subject_token=token,
        delegate_id=delegate_id,
        service=service,
        detail={"acceptance_id": acceptance["acceptance_id"], "ticket_no": acceptance["ticket_no"]},
    )
    store.save(state)
    return {"status": "completed", **acceptance}


def lookup_temporary_acceptance(
    state: Dict[str, Any],
    *,
    order_id: Optional[str] = None,
    public_number: Optional[str] = None,
    delegate_id: Optional[str] = None,
    token: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """After reopening, find who and which service a temporary point accepted.

    Resolves the opaque token to the holder's name through the eligibility
    records — an authorised lookup, not something dispatch performs.
    """
    records = _e(state)["eligibility"]["records"]
    results: List[Dict[str, Any]] = []
    for acc in _e(state)["temporary_acceptances"]:
        rec = records.get(acc["token"])
        if order_id and (rec or {}).get("appointment_id") != order_id:
            continue
        if public_number and (rec or {}).get("public_number") != public_number:
            continue
        if delegate_id and acc.get("delegate_id") != delegate_id:
            continue
        if token and acc.get("token") != token:
            continue
        results.append(
            {
                "acceptance_id": acc["acceptance_id"],
                "delegate_id": acc["delegate_id"],
                "public_number": (rec or {}).get("public_number"),
                "holder_name": (rec or {}).get("name"),
                "service": acc["service"],
                "ticket_no": acc["ticket_no"],
                "shift": acc["shift"],
            }
        )
    return results


# --------------------------------------------------------------------------- #
# Simulated insider error and third-party review (no original brought)
# --------------------------------------------------------------------------- #
def simulate_wrong_assignment(
    store: Store,
    state: Dict[str, Any],
    *,
    token: str,
    impostor_token: str,
    delegate_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Simulate staff sending the first dispatch to a namesake impostor.

    The impostor reuses the intended ``public_number`` in the ledger's
    ``original_appointment_id_expected`` field so the controlled record still
    ties the wrong hand-out back to the true original.  Dispatch itself only
    ever sees opaque tokens; the link stays in the eligibility ledger.
    """
    real = _rec_for(state, token)
    imp = _rec_for(state, impostor_token)
    if not real or not imp:
        raise KeyError("wrong-assignment 需要真实预约与冒充预约都已在资格岗登记")
    entry = _entry_for(state, token)
    if not entry or entry.get("status") != "scheduled":
        raise ValueError("只能对已排定的第一份派位模拟误发")
    target_delegate = delegate_id or entry.get("delegate_id")

    # Move the appointment to the impostor, leaving a ledger-visible trace.
    imp_entry = _e(state)["dispatch"]["entries"].setdefault(
        impostor_token, {"subject_token": impostor_token, "service": real["service"]}
    )
    imp_entry.update(
        {
            "delegate_id": target_delegate,
            "material_class": entry.get("material_class"),
            "ordering": dict(entry.get("ordering") or {}),
            "status": "scheduled",
            "original_appointment_id_expected": real["appointment_id"],
            "misassigned_from_token": token,
        }
    )
    entry["status"] = "misassigned"
    entry["misassigned_to_token"] = impostor_token
    real["status"] = "misassigned"
    imp["status"] = "scheduled"
    imp["assigned_delegate"] = target_delegate

    record = _ledger(
        store,
        state,
        event="misassigned_to_namesake",
        subject_token=token,
        delegate_id=target_delegate,
        service=real["service"],
        detail={
            "institution": CORRECTION_INSTITUTION,
            "expected_appointment_id": real["appointment_id"],
            "impostor_token": impostor_token,
            "impostor_name": imp.get("name"),
            "note": "同名但非实际持单人",
        },
    )
    store.save(state)
    return {
        "status": "misassigned",
        "true_token": token,
        "impostor_token": impostor_token,
        "delegate_id": target_delegate,
        "ledger_id": record["ledger_id"],
    }


def review_error(
    store: Store,
    state: Dict[str, Any],
    *,
    about_token: str,
    requester_token: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Eligibility handles a third party's request to review a misassignment.

    Because the affected holder has *not* brought their original, eligibility
    refuses to name them to dispatch and holds the freed slot pending evidence.
    It still voids the wrong hand-out from the controlled ledger and shows the
    supportable responsibility scope to authorised roles only.
    """
    real = _rec_for(state, about_token)
    if not real:
        raise KeyError(f"未知受理 token: {about_token}")
    wrong_entries = [
        item
        for item in _e(state)["dispatch"]["entries"].values()
        if item.get("status") in ("scheduled", "transferred")
        and item.get("original_appointment_id_expected") == real["appointment_id"]
        and item.get("subject_token") != about_token
    ]
    voided = []
    for wrong in wrong_entries:
        wrong["status"] = "voided_by_review"
        voided.append(wrong["subject_token"])
        did = wrong.get("delegate_id")
        if did in _e(state)["dispatch"]["delegates"]:
            _e(state)["dispatch"]["delegates"][did]["used"] = max(
                0, _e(state)["dispatch"]["delegates"][did]["used"] - 1
            )
        imp = _rec_for(state, wrong["subject_token"])
        if imp:
            imp["status"] = "voided"

    real["status"] = "pending_evidence"
    entry = _entry_for(state, about_token)
    if entry:
        entry["status"] = "pending_evidence"

    record = _ledger(
        store,
        state,
        event="error_reviewed_pending_evidence",
        subject_token=about_token,
        detail={
            "institution": CORRECTION_INSTITUTION,
            "requester_token": requester_token,
            "voided_tokens": voided,
            "outcome": "暂留待证 · 拒绝指名",
            "note": note,
        },
    )
    store.save(state)
    return {
        "outcome": "pending_evidence",
        "refused_to_name": True,
        "voided_tokens": voided,
        "institution": CORRECTION_INSTITUTION,
        "ledger_id": record["ledger_id"],
        "accountability": accountability_scope(state, token=about_token),
    }


def order_pending_queue(state: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Return pending bookings ordered by the de-identified ordering proof.

    Dispatch can run this without ever knowing who the applicants are.
    """
    pending = []
    for token, entry in _e(state)["dispatch"]["entries"].items():
        if entry.get("status") not in ("waiting", "proof_issued", None):
            continue
        ordering = entry.get("ordering") or {}
        if "precedence" not in ordering:
            continue
        pending.append(
            {
                "token": token,
                "ordering": dict(ordering),
                "service": entry.get("service"),
                "material_class": entry.get("material_class"),
            }
        )
    pending.sort(
        key=lambda r: (r["ordering"].get("precedence", 0), r["ordering"].get("ticket_rank", 0))
    )
    return pending


# --------------------------------------------------------------------------- #
# Single correction institution: original-appointment reconciliation
# --------------------------------------------------------------------------- #
def reconcile_by_original_appointment(
    store: Store,
    state: Dict[str, Any],
    *,
    token: str,
    original_appointment_id: str,
    brought_original: bool,
    replace_token: Optional[str] = None,
) -> Dict[str, Any]:
    """Re-process / refuse-to-name / hold pending, using one institution.

    * ``brought_original`` true  -> verify the original against the controlled
      ledger, void a wrong assignment, and re-process (补办) with a fresh
      de-identified ordering token.
    * false                      -> refuse to name the holder to dispatch and
      keep the item pending evidence (暂留待证).
    """
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")

    if not brought_original:
        rec["status"] = "pending_evidence"
        entry = _entry_for(state, token)
        if entry:
            entry["status"] = "pending_evidence"
        record = _ledger(
            store,
            state,
            event="reconcile_pending_evidence",
            subject_token=token,
            detail={
                "institution": CORRECTION_INSTITUTION,
                "original_appointment_id": original_appointment_id,
                "outcome": "暂留待证 · 拒绝指名",
            },
        )
        store.save(state)
        return {
            "outcome": "pending_evidence",
            "refused_to_name": True,
            "institution": CORRECTION_INSTITUTION,
            "ledger_id": record["ledger_id"],
        }

    if rec.get("appointment_id") != original_appointment_id:
        return {
            "outcome": "rejected",
            "reason": "original-does-not-match-appointment",
            "institution": CORRECTION_INSTITUTION,
        }

    # Find the wrong assignment recorded in the controlled ledger: the slot
    # committed to this original was issued to a different token.
    wrong_entries = [
        item
        for item in _e(state)["dispatch"]["entries"].values()
        if item.get("status") in ("scheduled", "transferred")
        and item.get("original_appointment_id_expected") == original_appointment_id
        and item.get("subject_token") != token
    ]
    voided = []
    for wrong in wrong_entries:
        wrong["status"] = "voided"
        voided.append(wrong["subject_token"])
        delegate_id = wrong.get("delegate_id")
        if delegate_id in _e(state)["dispatch"]["delegates"]:
            d = _e(state)["dispatch"]["delegates"][delegate_id]
            d["used"] = max(0, int(d["used"]) - 1)

    # Re-process the rightful holder with a fresh de-identified ordering token.
    new_token = secrets.token_hex(8)
    new_rec = dict(rec)
    new_rec.update(
        {
            "token": new_token,
            "status": "reprocessed",
            "precedence": rec["precedence"],
            "ticket_rank": rec["ticket_rank"],
        }
    )
    _e(state)["eligibility"]["records"][new_token] = new_rec
    rec["status"] = "reprocessed_superseded"
    new_entry = {
        "subject_token": new_token,
        "ordering": {"precedence": rec["precedence"], "ticket_rank": rec["ticket_rank"]},
        "service": rec["service"],
        "material_class": _material_for_record(rec),
        "status": "waiting",
        "fresh_after_reconcile": True,
    }
    _e(state)["dispatch"]["entries"][new_token] = new_entry
    record = _ledger(
        store,
        state,
        event="reconciled_reprocessed",
        subject_token=token,
        detail={
            "institution": CORRECTION_INSTITUTION,
            "original_appointment_id": original_appointment_id,
            "new_token": new_token,
            "voided_tokens": voided,
            "outcome": "补办",
        },
    )
    store.save(state)
    return {
        "outcome": "reprocessed",
        "new_token": new_token,
        "voided_tokens": voided,
        "institution": CORRECTION_INSTITUTION,
        "ledger_id": record["ledger_id"],
    }


# --------------------------------------------------------------------------- #
# Accountability & evidence policy
# --------------------------------------------------------------------------- #
def evidence_for_review_room(state: Dict[str, Any], token: str) -> Dict[str, Any]:
    """Full evidence usable only in the strictly authorised review room."""
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    return {key: rec.get(key) for key in EVIDENCE_REVIEW_ROOM_ONLY}


def evidence_for_temporary_point(state: Dict[str, Any], token: str) -> Dict[str, Any]:
    """The only evidence a temporary delegate point may ever see."""
    rec = _rec_for(state, token)
    if not rec:
        raise KeyError(f"未知受理 token: {token}")
    entry = _entry_for(state, token) or {}
    return {
        "public_number": rec.get("public_number"),
        "proof_id": entry.get("proof_id"),
        "ordering": entry.get("ordering"),
        "service": rec.get("service"),
        "material_class": entry.get("material_class"),
        "ticket_rank": rec.get("ticket_rank"),
    }


def _forbidden_keys_present(value: Any) -> List[str]:
    found: List[str] = []
    if isinstance(value, dict):
        for k, v in value.items():
            if k in EVIDENCE_NEVER_AT_TEMPORARY_POINT:
                found.append(k)
            found.extend(_forbidden_keys_present(v))
    elif isinstance(value, list):
        for item in value:
            found.extend(_forbidden_keys_present(item))
    return found


def assert_no_confidential_leak(state: Dict[str, Any]) -> None:
    """Guard: dispatch records must carry no confidential field *keys*.

    The invariant is structural: the dispatch store may hold opaque tokens,
    ordering integers and material classes, but never the fields that name a
    person, record special protection, or record why precedence differs.  A
    value that coincidentally matches a name (e.g. a public number) is not a
    leak; a leaked field is.
    """
    forbidden = sorted(set(_forbidden_keys_present(_e(state)["dispatch"])))
    if forbidden:
        raise AssertionError(f"调度台记录出现保密字段: {forbidden}")


def accountability_scope(
    state: Dict[str, Any], *, token: Optional[str] = None
) -> Dict[str, Any]:
    """Show authorised roles the supportable scope of responsibility.

    Built from the controlled ledger.  This is for eligibility/audit; it is not
    a dispatch fact and contains holder names, so dispatch must not call it.
    """
    ledger = _e(state)["ledger"]
    if token:
        ledger = [item for item in ledger if item.get("subject_token") == token]
    affected = sorted({item.get("subject_token") for item in ledger if item.get("subject_token")})
    return {
        "institution": CORRECTION_INSTITUTION,
        "records": ledger,
        "affected_tokens": affected,
        "supportable": [item["ledger_id"] for item in ledger],
        "note": "仅在严格授权的复核室使用；不得交给临时代办点或调度台。",
    }
