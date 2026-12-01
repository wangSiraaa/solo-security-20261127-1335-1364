"""Negative-cabinet custodianship.

Layers the physical-custody workflow on the slot-update controller:

* verification *families* are keyed by the approved component **digest**, so the
  same core installed under two brand names is one digest and therefore one
  family.  A digest may belong to only one family; re-registering it under a
  second family is rejected;
* each boot slot carries its own verification descriptor(s).  A *duty ticket*
  is signed only after a machine has actually taken over this shift
  (``last_boot`` is a same-shift pass).  It records the package used for that
  boot, the booted slot's verification components, and each component's
  family.  Material merely written into a spare slot never earns a ticket
  because it was never booted;
* a ticket with any booted verification component whose family cannot be found
  is *withheld* from evidence ("找不到家族的回执暂缓采信") rather than guessed;
* the two-machine *interlock* opens the cabinet only for a station pair whose
  same-shift duty tickets list disjoint, non-empty families.  A machine running
  on the other family's old slot (same family on both tickets) leaves the
  interlock closed even though both self-checks passed;
* the *borrow register* records each loan's period and the stations its
  borrower can reach.  Opening the cabinet locks both stations until the
  negatives are returned;
* *batch scheduling* keeps the largest number of whole loan slips, breaking
  ties toward the earlier-registered borrower.  A station already lent out this
  shift cannot serve a second loan; that slip stays on the register.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

from .errors import StateError
from .schedule import select_loans
from .security import sign_payload, verify_signature


def _norm(value: Any) -> str:
    text = str(value or "").strip()
    return text[2:] if text.startswith("./") else text


# --------------------------------------------------------------------------- #
# Verification families (keyed by digest)
# --------------------------------------------------------------------------- #
def register_family(
    state: Dict[str, Any], *, family: str, components: Sequence[Dict[str, Any]]
) -> Dict[str, Any]:
    """Register digest -> family.  One digest may not span two families."""
    if not family:
        raise StateError("家族名不能为空")
    if not components:
        raise StateError(f"家族 {family} 至少要登记一个核验组件")
    registry = state.setdefault("component_families", {})
    entry = registry.setdefault(
        family, {"family": family, "components": {}, "registered_seq": None}
    )
    if entry.get("registered_seq") is None:
        entry["registered_seq"] = int(state.get("next_family_seq", 1))
        state["next_family_seq"] = entry["registered_seq"] + 1
    for component in components:
        digest = _norm(component.get("digest"))
        if not digest:
            raise StateError("核验组件必须给出获准摘要 digest")
        owner = family_for_digest(state, digest)
        if owner is not None and owner != family:
            raise StateError(
                f"摘要 {digest} 已登记在家族 {owner} 名下；"
                "同一核心即使装在两个厂牌也只属于一个家族（按摘要登记）"
            )
        entry["components"][digest] = {
            "name": component.get("name", digest),
            "brand": component.get("brand", ""),
        }
    return entry


def family_for_digest(state: Dict[str, Any], digest: Optional[str]) -> Optional[str]:
    """The family that registered this exact digest, if any."""
    if not digest:
        return None
    for family, entry in state.get("component_families", {}).items():
        if digest in entry.get("components", {}):
            return family
    return None


# --------------------------------------------------------------------------- #
# Duty tickets
# --------------------------------------------------------------------------- #
def _booted_verification(machine: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Verification descriptors installed in the slot this shift booted."""
    last = machine.get("last_boot") or {}
    info = machine.get("slots", {}).get(last.get("slot"), {})
    return [dict(v) for v in (info.get("verification") or [])]


def _ticket_components(
    state: Dict[str, Any], machine: Dict[str, Any]
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Verification components of the booted slot, plus any missing a family."""
    components: List[Dict[str, Any]] = []
    unregistered: List[str] = []
    for descriptor in _booted_verification(machine):
        digest = _norm(descriptor.get("digest"))
        name = _norm(descriptor.get("name"))
        family = family_for_digest(state, digest)
        if family is None:
            unregistered.append(name)
            continue
        components.append(
            {
                "path": name,
                "name": descriptor.get("name"),
                "brand": descriptor.get("brand"),
                "digest": digest,
                "family": family,
            }
        )
    return sorted(components, key=lambda c: c["path"]), sorted(unregistered)


def _build_ticket(state: Dict[str, Any], machine: Dict[str, Any], shift: int) -> Dict[str, Any]:
    last = machine["last_boot"]
    slot = last["slot"]
    info = machine.get("slots", {}).get(slot, {})
    components, unregistered = _ticket_components(state, machine)
    ticket: Dict[str, Any] = {
        "schema": "museum-duty-ticket/v1",
        "ticket_id": f"DT-{machine['id']}-S{shift}",
        "machine": machine["id"],
        "shift": shift,
        "slot": slot,
        "generation": int(info.get("generation", last.get("generation", 0))),
        "order_id": info.get("order_id"),
        "package_set_digest": info.get("set_digest"),
        "receipt_id": last.get("receipt_id"),
        "components": components,
        "digests": sorted({c["digest"] for c in components}),
        "families": sorted({c["family"] for c in components}),
        "unregistered_components": unregistered,
    }
    ticket["signature"] = sign_payload(machine["device_secret"], ticket)
    return ticket


def issue_duty_tickets(state: Dict[str, Any], shift: Optional[int] = None) -> List[Dict[str, Any]]:
    """Sign (or reuse) one ticket per machine reflecting its latest takeover.

    Gated on ``last_boot`` being a same-shift pass, so writing a spare slot
    alone never produces a ticket.  If a machine takes over more than once in a
    shift, the ticket is rebuilt to match the latest booted slot; if its latest
    boot this shift failed, any stale ticket is withdrawn.
    """
    shift = int(state["clock"]["shift"] if shift is None else shift)
    issued: List[Dict[str, Any]] = []
    for machine in state["machines"].values():
        last = machine.get("last_boot") or {}
        same_shift_pass = last.get("shift") == shift and last.get("result") == "pass"
        existing = next(
            (t for t in machine.get("duty_tickets", []) if t.get("shift") == shift), None
        )
        if not same_shift_pass:
            # No takeover this shift (or the latest attempt failed): withdraw.
            if existing is not None:
                machine["duty_tickets"].remove(existing)
            continue
        if existing is None or existing.get("receipt_id") != last.get("receipt_id"):
            fresh = _build_ticket(state, machine, shift)
            if existing is not None:
                machine["duty_tickets"].remove(existing)
            machine.setdefault("duty_tickets", []).append(fresh)
            existing = fresh
        issued.append(existing)
    return issued


def verify_duty_ticket(state: Dict[str, Any], ticket: Dict[str, Any]) -> None:
    machine = state["machines"].get(ticket.get("machine"))
    if machine is None:
        raise StateError(f"当班票指向未知机器: {ticket.get('machine')}")
    if not verify_signature(machine["device_secret"], ticket):
        raise StateError("当班票设备签名无效")
    info = machine.get("slots", {}).get(ticket.get("slot"), {})
    if ticket.get("package_set_digest") != info.get("set_digest"):
        raise StateError("当班票所列包摘要与槽内材料不一致")


def _ticket_for(state: Dict[str, Any], machine_id: str, shift: int) -> Optional[Dict[str, Any]]:
    machine = state["machines"].get(machine_id)
    if machine is None:
        return None
    last = machine.get("last_boot") or {}
    if last.get("shift") != shift or last.get("result") != "pass":
        return None
    return next((t for t in machine.get("duty_tickets", []) if t.get("shift") == shift), None)


def _usable_ticket(ticket: Optional[Dict[str, Any]]) -> bool:
    return bool(ticket) and bool(ticket.get("families")) and not ticket.get("unregistered_components")


# --------------------------------------------------------------------------- #
# Interlock
# --------------------------------------------------------------------------- #
def evaluate_interlock(state: Dict[str, Any], shift: Optional[int] = None) -> Dict[str, Any]:
    """Can two stations jointly open the cabinet this shift?

    Returns the independent pair (if any).  A ticket mentioning an unregistered
    booted verification component is withheld from evidence.
    """
    shift = int(state["clock"]["shift"] if shift is None else shift)
    tickets = issue_duty_tickets(state, shift)

    usable: List[Dict[str, Any]] = []
    withheld: List[Dict[str, Any]] = []
    for ticket in tickets:
        verify_duty_ticket(state, ticket)
        (usable if _usable_ticket(ticket) else withheld).append(ticket)

    pair: List[Dict[str, Any]] = []
    reason = "本班没有实际接班、可采信的当班票"
    if len(usable) >= 2:
        reason = "可用当班票的家族彼此有交集，不能作为独立见证"
        for i in range(len(usable)):
            for j in range(i + 1, len(usable)):
                a, b = usable[i], usable[j]
                if set(a["families"]).isdisjoint(b["families"]):
                    pair = [a, b]
                    reason = "两张当班票的核验家族毫无交集，具备独立见证"
                    break
            if pair:
                break
    elif len(usable) == 1:
        reason = f"只有 {usable[0]['machine']} 一张可采信当班票，缺少独立见证"

    return {
        "shift": shift,
        "independent": bool(pair),
        "witnesses": pair,
        "usable": [t["ticket_id"] for t in usable],
        "withheld": [
            {"ticket": t["ticket_id"], "unregistered_components": t["unregistered_components"]}
            for t in withheld
        ],
        "reason": reason,
    }


def pair_independent(state: Dict[str, Any], a: str, b: str, shift: int) -> bool:
    """True when the two named machines' same-shift tickets list disjoint families."""
    ta = _ticket_for(state, a, shift)
    tb = _ticket_for(state, b, shift)
    if not _usable_ticket(ta) or not _usable_ticket(tb):
        return False
    assert ta is not None and tb is not None
    return set(ta["families"]).isdisjoint(tb["families"])


# --------------------------------------------------------------------------- #
# Borrow register
# --------------------------------------------------------------------------- #
def register_loan(
    state: Dict[str, Any],
    *,
    borrower: str,
    negative: str,
    start: int,
    end: int,
    machines: Sequence[str],
) -> Dict[str, Any]:
    """Record a loan: its period and the stations the borrower can reach."""
    if not borrower:
        raise StateError("借主不能为空")
    if not negative:
        raise StateError("领片单必须写明底片编号")
    if not (0 <= int(start) < int(end)):
        raise StateError("领片时段必须满足 0 <= start < end")
    machines = list(machines)
    if not machines:
        raise StateError("领片单必须写明借主能到的机位")
    for machine_id in machines:
        if machine_id not in state.get("machines", {}):
            raise StateError(f"领片单引用了未知机位: {machine_id}")
    seq = int(state.get("next_loan_seq", 1))
    state["next_loan_seq"] = seq + 1
    loan = {
        "id": f"LOAN-{seq:04d}",
        "seq": seq,
        "borrower": borrower,
        "negative": negative,
        "start": int(start),
        "end": int(end),
        "machines": machines,
        "registered_shift": int(state["clock"]["shift"]),
        "status": "pending",
        "stations": None,
    }
    state.setdefault("loans", []).append(loan)
    return loan


def _physically_locked(state: Dict[str, Any], machine_id: str) -> bool:
    """True while a committed, un-returned loan holds the station (锁到还片才释放)."""
    return machine_id in state.get("occupancy", {})


def _reachable_machines(state: Dict[str, Any], loan: Dict[str, Any]) -> List[str]:
    return sorted(m for m in loan["machines"] if m in state["machines"])


def _independent_pairs(
    state: Dict[str, Any], machines: Sequence[str], shift: int
) -> List[Tuple[str, str]]:
    pairs = []
    for i in range(len(machines)):
        for j in range(i + 1, len(machines)):
            a, b = machines[i], machines[j]
            if pair_independent(state, a, b, shift):
                pairs.append((a, b))
    return pairs


def _lockable_pair(
    state: Dict[str, Any], loan: Dict[str, Any], shift: int
) -> Optional[Tuple[str, str]]:
    """First independent witness pair whose stations are also physically free."""
    for pair in _independent_pairs(state, _reachable_machines(state, loan), shift):
        if not _physically_locked(state, pair[0]) and not _physically_locked(state, pair[1]):
            return pair
    return None


def plan_batch(state: Dict[str, Any], shift: Optional[int] = None) -> Dict[str, Any]:
    """Schedule the maximum number of whole loan slips over their time windows.

    Opening the cabinet locks both stations until the negatives come back, so a
    slip may open now only if two stations it can reach are an independent
    witness pair *and* physically free.  Over the whole batch we keep the largest
    number of whole, non-overlapping slips (tie -> earlier registration).  Slips
    that cannot be served -- their stations lent out by an un-returned loan, the
    interlock closed, or too few reachable stations -- remain on the register.
    """
    shift = int(state["clock"]["shift"] if shift is None else shift)
    interlock = evaluate_interlock(state, shift)

    pending = [
        loan
        for loan in state.get("loans", [])
        if loan["status"] in ("pending", "scheduled") and loan["end"] > shift
    ]
    reasons: Dict[str, str] = {}
    serviceable: List[Dict[str, Any]] = []
    for loan in pending:
        if not interlock["independent"]:
            reasons[loan["id"]] = "联锁闭合：" + interlock["reason"]
            continue
        machines = _reachable_machines(state, loan)
        if len(machines) < 2:
            reasons[loan["id"]] = "借主可达机位不足两站"
            continue
        if not _independent_pairs(state, machines, shift):
            reasons[loan["id"]] = "可达机位没有互不相交核验家族的独立见证对"
            continue
        if loan["start"] <= shift < loan["end"]:
            # An opening that would begin now must be able to lock two stations.
            if _lockable_pair(state, loan, shift) is None:
                busy = [m for m in machines if _physically_locked(state, m)]
                reasons[loan["id"]] = (
                    f"机位 {','.join(busy)} 已被未归还的领片单占用（保留申请，待还片后重排）"
                )
                continue
        serviceable.append(loan)

    chosen = select_loans(serviceable) if interlock["independent"] else []
    chosen_ids = {loan["id"] for loan in chosen}

    assignments: List[Dict[str, Any]] = []
    for loan in chosen:
        if loan["start"] <= shift < loan["end"]:
            pair = _lockable_pair(state, loan, shift)
            state.setdefault("occupancy", {})[pair[0]] = loan["id"]
            state["occupancy"][pair[1]] = loan["id"]
            loan["status"] = "committed"
            loan["committed_shift"] = shift
            locks_now = True
        else:
            pair = _independent_pairs(state, _reachable_machines(state, loan), shift)[0]
            loan["status"] = "scheduled"
            locks_now = False
        loan["stations"] = [pair[0], pair[1]]
        assignments.append(
            {
                "loan": loan["id"],
                "borrower": loan["borrower"],
                "negative": loan["negative"],
                "stations": [pair[0], pair[1]],
                "window": [loan["start"], loan["end"]],
                "independent_witness": True,
                "locks_now": locks_now,
            }
        )

    deferred = []
    for loan in pending:
        if loan["id"] in chosen_ids:
            continue
        reasons.setdefault(loan["id"], "时间窗与其他入选整单重叠，本批未排（保留申请）")
        deferred.append({"loan": loan["id"], "reason": reasons[loan["id"]]})

    return {
        "shift": shift,
        "interlock": interlock,
        "assignments": assignments,
        "committed": [a["loan"] for a in assignments if a["locks_now"]],
        "scheduled": [a["loan"] for a in assignments if not a["locks_now"]],
        "deferred": deferred,
        "occupancy": dict(state.get("occupancy", {})),
    }


def return_loan(state: Dict[str, Any], loan_id: str) -> Dict[str, Any]:
    """Returning the negatives releases the two stations tied up by the loan."""
    for loan in state.get("loans", []):
        if loan["id"] != loan_id:
            continue
        if loan["status"] != "committed":
            raise StateError(f"领片单 {loan_id} 不在已锁定状态，无法归还")
        occupancy = state.setdefault("occupancy", {})
        released = []
        for machine_id in loan.get("stations") or []:
            if occupancy.get(machine_id) == loan_id:
                del occupancy[machine_id]
                released.append(machine_id)
        loan["status"] = "returned"
        loan["returned_shift"] = int(state["clock"]["shift"])
        return {"loan": loan_id, "stations_released": released}
    raise StateError(f"找不到领片单: {loan_id}")


def custody_overview(state: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "shift": int(state["clock"]["shift"]),
        "families": {
            f: sorted(e.get("components", {}))
            for f, e in state.get("component_families", {}).items()
        },
        "occupancy": dict(state.get("occupancy", {})),
        "loans": [
            {
                "id": l["id"],
                "borrower": l["borrower"],
                "negative": l["negative"],
                "window": [l["start"], l["end"]],
                "machines": l["machines"],
                "status": l["status"],
                "stations": l.get("stations"),
            }
            for l in state.get("loans", [])
        ],
    }
