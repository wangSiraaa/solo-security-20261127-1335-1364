"""Sealing witnesses and the first-exhibition borrow window (simulation).

Two kinds of in-house witness heads can seal a digital negative digest:

* ``clock`` head - stamps a *possible time range* for the seal from the last
  trusted calibration, the elapsed local ticks and a drift bound.  Two seals can
  be ordered only when their ranges are disjoint; overlapping ranges stay
  undetermined (and, depending on the contract, pending).
* ``relay`` head - binds the digest of the previous receipt, and a courier
  carries the physical receipt to the other museum so the next seal must read
  the prior one before sealing.  Only a directly checkable predecessor relation
  orders two seals; two chains that never met cannot be compared.

The two heads are mutually exclusive: a clock head never relays and a relay head
never signs local wall time.  Exactly one service is installed per site before
opening.

A seal is rooted at the *specific* boot that really entered service (approved
components + the slot it booted from), recorded in the machine's durable
``successful_boots`` ledger, not at a local boot counter.  A reused component
after a rollback carries a different boot identity, and a local counter that
restarts from zero cannot forge an earlier boot.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .errors import StateError
from .security import canonical_json, sha256_bytes, sign_payload, verify_signature
from .store import Store, add_event, utc_now


SERVICE_TYPES = ("clock", "relay")
# Tolerance (in local ticks) when deciding whether two possible-time ranges are
# disjoint.  Ranges that merely touch stay "overlapping" -> not orderable.
ADJACENCY_EPSILON = 0


def _machines(state: Dict[str, Any]) -> Dict[str, Any]:
    return state.setdefault("machines", {})


def _machine(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    try:
        return state["machines"][machine_id]
    except KeyError as exc:
        raise StateError(f"未知机器号: {machine_id}") from exc


def _seals(state: Dict[str, Any]) -> Dict[str, Any]:
    return state.setdefault("seals", {})


def _borrow(state: Dict[str, Any]) -> Dict[str, Any]:
    return state.setdefault("borrow", {})


# ---------------------------------------------------------------------------
# Service installation
# ---------------------------------------------------------------------------


def install_witness(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    service: str,
    drift_bound: float = 2,
    drift_unit: str = "ticks",
    calibration: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Install the one validated witness head a machine uses before opening."""
    if service not in SERVICE_TYPES:
        raise StateError(f"见证服务必须是 {SERVICE_TYPES} 之一")
    machine = _machine(state, machine_id)
    if machine.get("witness"):
        existing = machine["witness"]
        if existing["service"] != service:
            raise StateError(
                f"{machine_id} 已在开馆前选定 {existing['service']} 见证服务，不能再改选 {service}"
            )
        return existing

    if calibration is None:
        calibration_shift = int(state.get("clock", {}).get("shift", 0))
        calibration = {
            "trusted_from_shift": calibration_shift,
            "trusted_at_local_tick": 0.0,
            "trusted_at_utc": utc_now(),
        }
    else:
        calibration = dict(calibration)
        calibration.setdefault("trusted_at_utc", utc_now())
    calibration.setdefault("trusted_from_shift", int(state.get("clock", {}).get("shift", 0)))
    calibration.setdefault("trusted_at_local_tick", 0.0)

    witness: Dict[str, Any] = {
        "machine": machine_id,
        "service": service,
        "drift_bound": float(drift_bound),
        "drift_unit": drift_unit,
        "installed_at": utc_now(),
        "calibration": calibration,
        "relay_counter": 0,
    }
    machine["witness"] = witness
    add_event(
        store,
        state,
        "witness_installed",
        f"{machine_id} 开馆前安装经校验的 {service} 见证头"
        + (f"（漂移上限 {drift_bound} {drift_unit}）" if service == "clock" else ""),
        machine_id=machine_id,
        service=service,
    )
    store.save(state)
    return witness


# ---------------------------------------------------------------------------
# Seal issuance
# ---------------------------------------------------------------------------


def _approved_slots(machine: Dict[str, Any]) -> List[str]:
    return sorted(
        name
        for name, slot in machine.get("slots", {}).items()
        if slot.get("approved") and slot.get("generation", 0) >= 5
    )


def _resolve_boot(
    machine: Dict[str, Any],
    *,
    boot_receipt_id: Optional[str],
    boot_epoch: Optional[int],
    slot: Optional[str],
) -> Optional[Dict[str, Any]]:
    boots = machine.get("successful_boots", [])
    candidates = boots
    if boot_receipt_id is not None:
        candidates = [b for b in candidates if b.get("receipt_id") == boot_receipt_id]
    if boot_epoch is not None:
        candidates = [b for b in candidates if int(b.get("epoch", -1)) == int(boot_epoch)]
    if slot is not None:
        candidates = [b for b in candidates if b.get("slot") == slot]
    if not candidates:
        return None
    return candidates[-1]


def issue_seal(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    film_digest: str,
    boot_receipt_id: Optional[str] = None,
    boot_epoch: Optional[int] = None,
    slot: Optional[str] = None,
    local_tick: Optional[float] = None,
    previous_seal_id: Optional[str] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Issue one boot identity sealing receipt bound to a real successful boot."""
    machine = _machine(state, machine_id)
    if not film_digest:
        raise StateError("封存单必须绑定底片摘要")
    witness = machine.get("witness")
    if not witness:
        raise StateError(f"{machine_id} 尚未安装见证头，不能封存")

    if boot_receipt_id is None and boot_epoch is None and slot is None:
        # Default: the most recent genuinely successful boot.
        boots = machine.get("successful_boots", [])
        if not boots:
            raise StateError(f"{machine_id} 没有可绑定的成功开机，不能签发封存单")
        boot_receipt_id = boots[-1]["receipt_id"]

    boot = _resolve_boot(
        machine,
        boot_receipt_id=boot_receipt_id,
        boot_epoch=boot_epoch,
        slot=slot,
    )
    if boot is None:
        raise StateError(
            f"{machine_id} 找不到绑定到该次真实成功开机的记录；"
            "封存只能以实际成功启动的槽与获准组件为根"
        )
    approved_slots = _approved_slots(machine)
    if boot["slot"] not in approved_slots:
        raise StateError(
            f"{machine_id} 的 {boot['slot']} 槽不是获准组件槽，不能作为封存根"
        )

    receipts = {r["receipt_id"]: r for r in machine.get("receipts", [])}
    receipt = receipts.get(boot["receipt_id"])
    if not receipt or receipt.get("result") != "pass":
        raise StateError("绑定的开机不是一次成功开机")
    # The real boot's signed receipt must be intact for this boot identity.
    if not verify_signature(machine["device_secret"], receipt):
        raise StateError("绑定开机的签名回执校验失败，拒绝封存")

    service = witness["service"]
    if service == "clock" and previous_seal_id is not None:
        raise StateError("钟头不会为收条做接力见证，拒绝 previous_seal 参数")
    if service == "relay" and local_tick is not None:
        raise StateError("接力头不会签当地墙钟，拒绝 local_tick 参数")
    seal: Dict[str, Any] = {
        "schema": "museum-seal/v1",
        "seal_id": None,  # assigned below
        "machine": machine_id,
        "service": service,
        "film_digest": film_digest,
        "boot": {
            "receipt_id": boot["receipt_id"],
            "epoch": int(boot["epoch"]),
            "slot": boot["slot"],
            "generation": int(boot["generation"]),
            "package_set_digest": boot.get("package_set_digest"),
            "slot_set_digest": machine["slots"][boot["slot"]].get("set_digest"),
            "approved_components": [
                {"name": c.get("name"), "path": c.get("path"), "role": c.get("role", "companion")}
                for c in machine["slots"][boot["slot"]].get("components", [])
            ],
            "receipt_signature": receipt["signature"],
        },
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "issued_at": utc_now(),
        "note": note,
        "evidence": {},
        "status": "sealed",
    }

    if service == "clock":
        seal["evidence"] = _clock_evidence(witness, state, local_tick=local_tick)
    else:
        seal["evidence"] = _relay_evidence(
            machine, state, previous_seal_id=previous_seal_id
        )
        witness["relay_counter"] = int(witness.get("relay_counter", 0)) + 1
        seal["evidence"]["relay_index"] = witness["relay_counter"]

    body = {k: v for k, v in seal.items() if k not in ("seal_id", "signature")}
    seal["seal_id"] = "S-" + sha256_bytes(canonical_json(body)).split(":", 1)[1][:16]
    seal["signature"] = sign_payload(machine["device_secret"], seal)
    _seals(state)[seal["seal_id"]] = seal
    add_event(
        store,
        state,
        "seal_issued",
        f"{machine_id} 用 {service} 见证头为底片封存，绑定真实成功开机 {boot['receipt_id']}（第 {boot['epoch']} 次成功开机身份）。",
        machine_id=machine_id,
        seal_id=seal["seal_id"],
        service=service,
        boot_receipt_id=boot["receipt_id"],
        boot_epoch=boot["epoch"],
    )
    store.save(state)
    return seal


def _clock_evidence(
    witness: Dict[str, Any],
    state: Dict[str, Any],
    *,
    local_tick: Optional[float],
) -> Dict[str, Any]:
    cal = witness["calibration"]
    drift = float(witness["drift_bound"])
    current_shift = int(state.get("clock", {}).get("shift", 0))
    if local_tick is None:
        # Default local clock: monotonic local ticks since calibration, where one
        # museum shift is one local tick unit.
        elapsed = float(current_shift - int(cal.get("trusted_from_shift", 0)))
    else:
        elapsed = float(local_tick) - float(cal.get("trusted_at_local_tick", 0.0))
    elapsed = max(0.0, elapsed)
    center = float(cal.get("trusted_from_shift", 0)) + elapsed
    low = center - drift
    high = center + drift
    return {
        "kind": "clock",
        "calibration": {
            "trusted_from_shift": cal.get("trusted_from_shift"),
            "trusted_at_local_tick": cal.get("trusted_at_local_tick"),
            "trusted_at_utc": cal.get("trusted_at_utc"),
        },
        "elapsed_ticks": elapsed,
        "drift_bound": drift,
        "drift_unit": witness.get("drift_unit", "ticks"),
        "possible_low": low,
        "possible_high": high,
        "possible_range": [low, high],
    }


def _relay_evidence(
    machine: Dict[str, Any],
    state: Dict[str, Any],
    *,
    previous_seal_id: Optional[str],
) -> Dict[str, Any]:
    seals = _seals(state)
    if not previous_seal_id:
        # A chain genesis.  It is a legitimate first node, but it deliberately
        # references no predecessor: two genesis chains never merged cannot be
        # ordered against each other.
        return {
            "kind": "relay",
            "prev_seal_id": None,
            "prev_digest": None,
            "prev_machine": None,
            "prev_boot_receipt_id": None,
            "chain_tail": None,
            "genesis": True,
        }
    prev = seals.get(previous_seal_id)
    if prev is None:
        raise StateError(f"前序签收 {previous_seal_id} 不存在")
    # The other museum's courier must have physically delivered a verifiable
    # receipt: check its signature and that it really was sealed before.
    prev_machine = _machine(state, prev["machine"])
    if not verify_signature(prev_machine["device_secret"], prev):
        raise StateError("前序签收摘要签名无法核对，接力见证拒绝封存")
    return {
        "kind": "relay",
        "prev_seal_id": prev["seal_id"],
        "prev_digest": digest_of_seal(prev),
        "prev_machine": prev["machine"],
        "prev_boot_receipt_id": prev.get("boot", {}).get("receipt_id"),
        "chain_tail": prev["seal_id"],
        "genesis": False,
    }


def digest_of_seal(seal: Dict[str, Any]) -> str:
    """Digest a courier can carry and the next museum must read before sealing."""
    return sha256_bytes(canonical_json({k: v for k, v in seal.items() if k != "signature"}))


# ---------------------------------------------------------------------------
# Evidence ordering
# ---------------------------------------------------------------------------


def _overlaps(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    a_low, a_high = float(a["possible_low"]), float(a["possible_high"])
    b_low, b_high = float(b["possible_low"]), float(b["possible_high"])
    return not (a_high + ADJACENCY_EPSILON < b_low or b_high + ADJACENCY_EPSILON < a_low)


def order_seals(
    seal_a: Dict[str, Any],
    seal_b: Dict[str, Any],
    seals: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Return ``earlier`` in {'A', 'B', 'undetermined'} with a reason.

    ``seals`` is the persistent seal registry (needed to walk relay chains).
    """
    if seal_a["service"] != seal_b["service"]:
        return {
            "earlier": "undetermined",
            "reason": "两馆使用不同见证服务（钟头/接力头证据不可混用）",
        }

    if seal_a["service"] == "clock":
        ev_a, ev_b = seal_a["evidence"], seal_b["evidence"]
        if _overlaps(ev_a, ev_b):
            return {
                "earlier": "undetermined",
                "reason": (
                    f"时间范围交叠：A=[{ev_a['possible_low']},{ev_a['possible_high']}] "
                    f"B=[{ev_b['possible_low']},{ev_b['possible_high']}]，"
                    "没有交换消息时不能凭钟头分出先后"
                ),
            }
        if float(ev_a["possible_high"]) < float(ev_b["possible_low"]):
            return {
                "earlier": "A",
                "reason": f"A 的可信范围上界 {ev_a['possible_high']} < B 的下界 {ev_b['possible_low']}",
                "witness": "甲先",
            }
        return {
            "earlier": "B",
            "reason": f"B 的可信范围上界 {ev_b['possible_high']} < A 的下界 {ev_a['possible_low']}",
            "witness": "乙先",
        }

    # Relay: only a directly checkable predecessor relation orders seals.
    a_prev = seal_a["evidence"].get("prev_seal_id")
    b_prev = seal_b["evidence"].get("prev_seal_id")
    if a_prev == seal_b["seal_id"]:
        return {"earlier": "B", "reason": f"B 的签收摘要被 A 读取（A 前序={a_prev}）", "witness": "乙先"}
    if b_prev == seal_a["seal_id"]:
        return {"earlier": "A", "reason": f"A 的签收摘要被 B 读取（B 前序={b_prev}）", "witness": "甲先"}
    # Follow each tail's own predecessor chain.  A seal that is an ancestor of
    # the other on a single merged chain is earlier; two chains that never met
    # (e.g. two genesis chains) cannot be compared.
    ancestry_b = _ancestry(seals, b_prev)
    ancestry_a = _ancestry(seals, a_prev)
    if seal_a["seal_id"] in ancestry_b:
        return {"earlier": "A", "reason": "A 是 B 链上的前序节点（同一汇合链）", "witness": "甲先"}
    if seal_b["seal_id"] in ancestry_a:
        return {"earlier": "B", "reason": "B 是 A 链上的前序节点（同一汇合链）", "witness": "乙先"}
    return {
        "earlier": "undetermined",
        "reason": "两条接力链从未汇合，缺少可核对的前序关系，不能比较",
    }


def _ancestry(seals: Optional[Dict[str, Any]], seal_id: Optional[str]) -> set:
    seals = seals or {}
    seen: set = set()
    cursor = seal_id
    while cursor and cursor not in seen:
        seen.add(cursor)
        node = seals.get(cursor)
        if node is None:
            break
        cursor = node.get("evidence", {}).get("prev_seal_id")
    return seen


def evaluate(
    seal_a: Dict[str, Any],
    seal_b: Dict[str, Any],
    seals: Optional[Dict[str, Any]] = None,
    *,
    clock_drift_override: Optional[float] = None,
    drop_predecessor: bool = False,
) -> Dict[str, Any]:
    """Re-evaluate two seals without persisting, for contract what-ifs.

    ``clock_drift_override`` widens/narrows both clock ranges around their
    centers; ``drop_predecessor`` removes the relay predecessor that one museum
    actually received.  Both are counterfactuals used to show an issuable pair
    returning to *undetermined*.
    """
    seals = seals or {}

    def _under(seal: Dict[str, Any]) -> Dict[str, Any]:
        copy = {k: v for k, v in seal.items()}
        copy["evidence"] = dict(seal.get("evidence", {}))
        if drop_predecessor and copy["service"] == "relay":
            copy["evidence"]["prev_seal_id"] = None
        if clock_drift_override is not None and copy["service"] == "clock":
            ev = copy["evidence"]
            center = (float(ev["possible_low"]) + float(ev["possible_high"])) / 2.0
            ev["possible_low"] = center - float(clock_drift_override)
            ev["possible_high"] = center + float(clock_drift_override)
        return copy

    return order_seals(_under(seal_a), _under(seal_b), seals)


# ---------------------------------------------------------------------------
# Borrow window
# ---------------------------------------------------------------------------


def register_loan(
    store: Store,
    state: Dict[str, Any],
    *,
    loan_id: str,
    film_digest: str,
    venue_territories: List[str],
    note: str = "",
) -> Dict[str, Any]:
    borrow = _borrow(state)
    loans = borrow.setdefault("loans", {})
    if loan_id in loans:
        raise StateError(f"借约 {loan_id} 已登记")
    record = {
        "loan_id": loan_id,
        "film_digest": film_digest,
        "venue_territories": list(venue_territories),
        "status": "active",
        "registered_at": utc_now(),
        "note": note,
    }
    loans[loan_id] = record
    add_event(
        store,
        state,
        "loan_registered",
        f"登记当期首展借约 {loan_id}，底片摘要匹配，使用地域={venue_territories}",
        loan_id=loan_id,
    )
    store.save(state)
    return record


def register_master(
    store: Store,
    state: Dict[str, Any],
    *,
    master_id: str,
    film_digest: str,
    holder: str = "vault",
) -> Dict[str, Any]:
    borrow = _borrow(state)
    masters = borrow.setdefault("masters", {})
    record = {
        "master_id": master_id,
        "film_digest": film_digest,
        "holder": holder,
        "status": "in_vault",
        "registered_at": utc_now(),
    }
    masters[master_id] = record
    add_event(
        store,
        state,
        "master_registered",
        f"登记底部母版 {master_id}（在库），底片摘要匹配",
        master_id=master_id,
    )
    store.save(state)
    return record


def _get_seal(state: Dict[str, Any], seal_id: str) -> Dict[str, Any]:
    seal = _seals(state).get(seal_id)
    if seal is None:
        raise StateError(f"封存单 {seal_id} 不存在")
    return seal


def submit_pair(
    store: Store,
    state: Dict[str, Any],
    *,
    pair_id: str,
    seal_a: str,
    seal_b: str,
    loan_id: str,
    master_id: str,
    venue: str,
    arrive_order: Optional[List[str]] = None,
    note: str = "",
) -> Dict[str, Any]:
    """Accept two museums' independent seals and decide a unique borrow slip.

    Arrival order at the in-house desk is recorded but explicitly *not* used as
    evidence of precedence.
    """
    borrow = _borrow(state)
    pairs = borrow.setdefault("pairs", {})
    if pair_id in pairs:
        raise StateError(f"申领对 {pair_id} 已受理")

    seal_a_rec = _get_seal(state, seal_a)
    seal_b_rec = _get_seal(state, seal_b)
    if seal_a_rec["film_digest"] != seal_b_rec["film_digest"]:
        raise StateError("两张封存单的底片摘要不一致，不能组成一对")
    loan = borrow.get("loans", {}).get(loan_id)
    if loan is None:
        raise StateError(f"借约 {loan_id} 不存在")
    master = borrow.get("masters", {}).get(master_id)
    if master is None:
        raise StateError(f"母版 {master_id} 不存在")

    pair = {
        "pair_id": pair_id,
        "seals": [seal_a, seal_b],
        "machines": [seal_a_rec["machine"], seal_b_rec["machine"]],
        "seal_by_machine": {
            seal_a_rec["machine"]: seal_a,
            seal_b_rec["machine"]: seal_b,
        },
        "film_digest": seal_a_rec["film_digest"],
        "loan_id": loan_id,
        "master_id": master_id,
        "venue": venue,
        "arrival_order": list(arrive_order) if arrive_order else [],
        "accepted_at": utc_now(),
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "note": note,
        "status": "pending",
        "reason": "",
        "borrow_slip": None,
        "override": None,
    }

    # The unique master must still match the film and be sitting in the vault.
    if master["film_digest"] != loan["film_digest"]:
        pair["override"] = _make_override(
            state,
            kind="master_film_mismatch",
            reason="实际在库母版与借约底片摘要不一致，不能签出母版",
            pair=pair,
        )
        pair["status"] = "pending"
        pair["reason"] = pair["override"]["reason"]
        pairs[pair_id] = pair
        _log_pair(store, state, pair)
        store.save(state)
        return pair
    if loan["status"] != "active":
        pair["override"] = _make_override(
            state,
            kind="loan_not_active",
            reason=f"借约 {loan_id} 当前不是 active（{loan['status']}），不能签出母版",
            pair=pair,
        )
        pair["status"] = "pending"
        pair["reason"] = pair["override"]["reason"]
        pairs[pair_id] = pair
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    decision = order_seals(seal_a_rec, seal_b_rec, _seals(state))
    pair["ordering"] = decision

    early = decision["earlier"]
    if early == "A":
        early_seal, late_seal = seal_a_rec, seal_b_rec
    elif early == "B":
        early_seal, late_seal = seal_b_rec, seal_a_rec
    else:
        early_seal, late_seal = None, None

    if early_seal is None:
        pair["status"] = "pending"
        pair["reason"] = decision["reason"]
        pairs[pair_id] = pair
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    # Two seals that evidence cannot order -> keep both claims and leave master.
    # (handled above).  Now territory must cover the venue, and the master must
    # be available, or we cannot issue.
    if venue not in loan["venue_territories"]:
        pair["override"] = _make_override(
            state,
            kind="territory_excluded",
            reason=f"借约使用地域 {loan['venue_territories']} 不涵盖申领场馆 {venue}，可查先后但不得签出母版",
            pair=pair,
            testimony=decision,
        )
        pair["status"] = "pending"
        pair["reason"] = pair["override"]["reason"]
        pairs[pair_id] = pair
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    if master.get("status") != "in_vault" or master.get("holder") != "vault":
        pair["status"] = "pending"
        pair["reason"] = f"母版 {master_id} 已不在库，不能再次签出"
        # still expose ordering so both can verify precedence
        pairs[pair_id] = pair
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    slip = _issue_slip(
        store,
        state,
        pair=pair,
        early_seal=early_seal,
        late_seal=late_seal,
        loan=loan,
        master=master,
        venue=venue,
    )
    pair["borrow_slip"] = slip["slip_id"]
    pair["status"] = "issued"
    pair["reason"] = f"证据可定 {early_seal['machine']} 在先，母版在库且借约涵盖该地域，签发唯一借用件"
    pairs[pair_id] = pair
    _log_pair(store, state, pair)
    store.save(state)
    return pair


def _make_override(
    state: Dict[str, Any],
    *,
    kind: str,
    reason: str,
    pair: Dict[str, Any],
    testimony: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    return {
        "kind": kind,
        "reason": reason,
        "testimony": testimony,
        "by": "museum-contract",
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "at": utc_now(),
        "master_left_in_vault": True,
    }


def _issue_slip(
    store: Store,
    state: Dict[str, Any],
    *,
    pair: Dict[str, Any],
    early_seal: Dict[str, Any],
    late_seal: Dict[str, Any],
    loan: Dict[str, Any],
    master: Dict[str, Any],
    venue: str,
) -> Dict[str, Any]:
    borrow = _borrow(state)
    slips = borrow.setdefault("slips", {})
    slip_id = f"BORROW-{pair['pair_id']}"
    counter = len(slips) + 1
    slip = {
        "schema": "museum-borrow-slip/v1",
        "slip_id": slip_id,
        "pair_id": pair["pair_id"],
        "unique": True,
        "film_digest": pair["film_digest"],
        "master_id": master["master_id"],
        "loan_id": loan["loan_id"],
        "venue": venue,
        "early_machine": early_seal["machine"],
        "early_seal": early_seal["seal_id"],
        "late_machine": late_seal["machine"],
        "late_seal": late_seal["seal_id"],
        "ordering_reason": pair.get("ordering", {}).get("reason"),
        "issued_at": utc_now(),
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "sequence": counter,
    }
    slip["signature"] = sign_payload(f"borrow-window-{loan['loan_id']}", slip)
    slips[slip_id] = slip
    master["status"] = "on_loan"
    master["holder"] = venue
    master["loaned_to"] = venue
    master["loan_slip"] = slip_id
    master["loan_id"] = loan["loan_id"]
    add_event(
        store,
        state,
        "master_loaned_out",
        f"母版 {master['master_id']} 依据唯一借用件 {slip_id} 签出到 {venue}；此后不得重复借出。",
        pair_id=pair["pair_id"],
        slip_id=slip_id,
        master_id=master["master_id"],
    )
    store.save(state)
    return slip


def _log_pair(store: Store, state: Dict[str, Any], pair: Dict[str, Any]) -> None:
    if pair["status"] == "issued":
        add_event(
            store,
            state,
            "borrow_issued",
            f"申领对 {pair['pair_id']} 签发唯一借用件 {pair['borrow_slip']}：{pair['reason']}",
            pair_id=pair["pair_id"],
        )
    else:
        add_event(
            store,
            state,
            "borrow_pending",
            f"申领对 {pair['pair_id']} 保留双方申领、母版留库，未签出：{pair['reason']}",
            pair_id=pair["pair_id"],
        )


def resolve_pair(
    store: Store,
    state: Dict[str, Any],
    pair_id: str,
    *,
    loan_id: Optional[str] = None,
    master_id: Optional[str] = None,
    decide_by: Optional[str] = None,
    reason: str = "",
) -> Dict[str, Any]:
    """Reconsider a pending pair when new valid evidence appears.

    The master is re-checked; a unique borrow slip is issued only when the pair
    becomes decidable and the contract (territory, active loan, vault master)
    permits it.  If the master was already lent from an earlier slip, it stays
    out of the vault and no second slip is issued.
    """
    borrow = _borrow(state)
    pairs = borrow.setdefault("pairs", {})
    pair = pairs.get(pair_id)
    if pair is None:
        raise StateError(f"申领对 {pair_id} 不存在")
    if pair["status"] == "issued":
        return pair  # idempotent; never re-lend the same master

    seal_a_rec = _get_seal(state, pair["seals"][0])
    seal_b_rec = _get_seal(state, pair["seals"][1])

    decision = order_seals(seal_a_rec, seal_b_rec, _seals(state))
    # A maintainer cannot override undecidable evidence into a slip; the
    # decision always comes from order_seals above, never from decide_by.
    pair["ordering"] = decision
    effective_loan = borrow["loans"].get(loan_id or pair["loan_id"])
    effective_master = borrow["masters"].get(master_id or pair["master_id"])
    if effective_loan is None or effective_master is None:
        raise StateError("补正借约或母版号不存在")

    early = decision["earlier"]
    if early == "A":
        early_seal, late_seal = seal_a_rec, seal_b_rec
    elif early == "B":
        early_seal, late_seal = seal_b_rec, seal_a_rec
    else:
        early_seal = late_seal = None

    if early_seal is None:
        pair["status"] = "pending"
        pair["reason"] = decision["reason"]
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    # Master already dispatched by another slip -> never re-lend.
    if effective_master.get("status") == "on_loan":
        pair["status"] = "pending"
        pair["reason"] = (
            f"母版 {effective_master['master_id']} 已依据 {effective_master.get('loan_slip')} 签出，"
            "不得重复借出；保留申领供双方查证先后"
        )
        pair["ordering"] = decision
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    if effective_master["film_digest"] != effective_loan["film_digest"]:
        pair["status"] = "pending"
        pair["reason"] = "实际在库母版与借约底片摘要不一致，不能签出"
        _log_pair(store, state, pair)
        store.save(state)
        return pair
    if effective_loan["status"] != "active":
        pair["status"] = "pending"
        pair["reason"] = f"借约当前不是 active（{effective_loan['status']}）"
        _log_pair(store, state, pair)
        store.save(state)
        return pair
    if pair["venue"] not in effective_loan["venue_territories"]:
        pair["override"] = _make_override(
            state,
            kind="territory_excluded",
            reason=f"借约使用地域 {effective_loan['venue_territories']} 不涵盖 {pair['venue']}，可查先后但不得签出母版",
            pair=pair,
            testimony=decision,
        )
        pair["status"] = "pending"
        pair["reason"] = pair["override"]["reason"]
        _log_pair(store, state, pair)
        store.save(state)
        return pair
    if effective_master.get("status") != "in_vault" or effective_master.get("holder") != "vault":
        pair["status"] = "pending"
        pair["reason"] = f"母版 {effective_master['master_id']} 已不在库，不能再次签出"
        _log_pair(store, state, pair)
        store.save(state)
        return pair

    slip = _issue_slip(
        store,
        state,
        pair=pair,
        early_seal=early_seal,
        late_seal=late_seal,
        loan=effective_loan,
        master=effective_master,
        venue=pair["venue"],
    )
    pair["borrow_slip"] = slip["slip_id"]
    pair["status"] = "issued"
    pair["reason"] = f"补正有效证据后 {early_seal['machine']} 在先，签发唯一借用件"
    pair["resolved_at"] = utc_now()
    if decide_by:
        pair["resolved_by"] = decide_by
        pair["resolve_note"] = reason
    _log_pair(store, state, pair)
    store.save(state)
    return pair


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def pair_view(state: Dict[str, Any], pair_id: str) -> Dict[str, Any]:
    pair = _borrow(state).get("pairs", {}).get(pair_id)
    if pair is None:
        raise StateError(f"申领对 {pair_id} 不存在")
    master = _borrow(state).get("masters", {}).get(pair.get("master_id"), {})
    slip = None
    if pair.get("borrow_slip"):
        slip = _borrow(state).get("slips", {}).get(pair["borrow_slip"])
    return {
        "pair_id": pair_id,
        "status": pair["status"],
        "reason": pair["reason"],
        "seals": pair["seals"],
        "machines": pair["machines"],
        "arrival_order": pair.get("arrival_order", []),
        "arrival_order_is_evidence": False,
        "ordering": pair.get("ordering"),
        "override": pair.get("override"),
        "master": {
            "master_id": master.get("master_id"),
            "status": master.get("status"),
            "holder": master.get("holder"),
            "loan_slip": master.get("loan_slip"),
        },
        "borrow_slip": slip,
        "loan_id": pair.get("loan_id"),
        "venue": pair.get("venue"),
    }


def lookup(state: Dict[str, Any], ident: str) -> Dict[str, Any]:
    """Look up a pair, seal, or borrow slip by a single number."""
    borrow = _borrow(state)
    if ident in borrow.get("pairs", {}):
        return {"kind": "pair", **pair_view(state, ident)}
    if ident in borrow.get("slips", {}):
        slip = borrow["slips"][ident]
        return {"kind": "slip", "slip": slip, "pair": pair_view(state, slip["pair_id"])}
    if ident in _seals(state):
        seal = _seals(state)[ident]
        return {"kind": "seal", "seal": seal}
    # Try to resolve by pair id embedded in a slip id.
    raise StateError(f"找不到单号 {ident}")
