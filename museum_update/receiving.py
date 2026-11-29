"""Receiving duty store: arrival decision, quarantine locations, contracts.

The receiving museum owns this side of the business.  It decides from the
*physical* evidence — seals actually received, its own quarantine locations
and the target-machine assembly rules — which bags enter installable
inventory and which stay sealed, then signs off only after a real
installation and trial start.

Key commitments encoded here:

* an occupied overnight quarantine location changes physical handling:
  the consignment is held rather than directly signed for;
* a candidate booking receipt (候选回单) is legal at registration but never
  locks a chassis — designation happens only against an intact witness
  chain and an actually admissible bag;
* a bag consumed by one contract can never be re-issued to another, and a
  signed-off contract cannot be erased to free its chassis.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from .errors import TransportError
from .security import set_digest
from .store import utc_now
from .transport import (
    BAG_ADMITTED,
    BAG_CONSUMED,
    BAG_IN_TRANSIT,
    BAG_RESERVED,
    BAG_SEALED_HOLD,
    BOX_JOINT_SEAL,
    FreightStore,
    evaluate_arrival,
)

# Contract lifecycle.
CONTRACT_CANDIDATE = "candidate"          # booked, no bag locked
CONTRACT_DESIGNATED = "designated"        # bag set reserved against real evidence
CONTRACT_INSTALLED = "installed"          # controller wrote the slot
CONTRACT_SIGNED_OFF = "signed_off"        # trial passed and the store signed
CONTRACT_TRIAL_FAILED = "trial_failed"    # trial failed before sign-off; reservation released
CONTRACT_VOID = "void"                    # only allowed before sign-off

LOCATION_BLOCKED = "blocked_pending_location"


def initial_receiving_state() -> Dict[str, Any]:
    return {
        "schema": "museum-receiving-state/v1",
        "next_event_seq": 1,
        "next_contract_seq": 1,
        "locations": {},
        "assembly_rules": {},
        "consignments": {},
        "bags": {},
        "contracts": {},
        "release_notes": {},
        "events": [],
    }


def _event(store: FreightStore, state: Dict[str, Any], kind: str, message: str, **details: Any) -> Dict[str, Any]:
    seq = int(state["next_event_seq"])
    event = {"seq": seq, "at": utc_now(), "kind": kind, "message": message, "details": details}
    state["next_event_seq"] = seq + 1
    state.setdefault("events", []).append(event)
    store.append_journal(event)
    return event


# --------------------------------------------------------------------------- #
# Store-owned configuration: quarantine locations and assembly rules
# --------------------------------------------------------------------------- #


def register_location(store: FreightStore, state: Dict[str, Any], location_id: str, *, note: str = "") -> None:
    if location_id in state["locations"]:
        raise TransportError(f"待验库位已登记: {location_id}")
    state["locations"][location_id] = {"id": location_id, "occupied_by": None, "note": note}
    _event(store, state, "location_registered", f"值班库登记到货待验库位 {location_id}。", location_id=location_id)
    store.save_receiving(state)


def occupy_location(store: FreightStore, state: Dict[str, Any], location_id: str, reference: str) -> None:
    location = state["locations"].get(location_id)
    if location is None:
        raise TransportError(f"未知待验库位: {location_id}")
    if location["occupied_by"] is not None:
        raise TransportError(f"库位 {location_id} 已被 {location['occupied_by']} 占用")
    location["occupied_by"] = reference
    _event(store, state, "location_occupied", f"待验库位 {location_id} 被其他单 {reference} 占用。",
           location_id=location_id, reference=reference)
    store.save_receiving(state)


def release_location(store: FreightStore, state: Dict[str, Any], location_id: str) -> None:
    location = state["locations"].get(location_id)
    if location is None:
        raise TransportError(f"未知待验库位: {location_id}")
    if location["occupied_by"] is None:
        raise TransportError(f"库位 {location_id} 本就空闲")
    reference = location["occupied_by"]
    location["occupied_by"] = None
    _event(store, state, "location_released", f"待验库位 {location_id} 已释放（原占用 {reference}）。",
           location_id=location_id, reference=reference)
    store.save_receiving(state)


def register_assembly_rule(
    store: FreightStore,
    state: Dict[str, Any],
    rule_id: str,
    *,
    machine_id: str,
    required_roles: List[str],
    note: str = "",
) -> None:
    if rule_id in state["assembly_rules"]:
        raise TransportError(f"装配规则已登记: {rule_id}")
    if not required_roles:
        raise TransportError("装配规则至少要求一个袋角色")
    state["assembly_rules"][rule_id] = {
        "id": rule_id,
        "machine_id": machine_id,
        "required_roles": sorted(required_roles),
        "note": note,
    }
    _event(store, state, "assembly_rule_registered",
           f"目的机 {machine_id} 装配规则 {rule_id} 要求角色 {sorted(required_roles)}。",
           rule_id=rule_id, machine_id=machine_id)
    store.save_receiving(state)


# --------------------------------------------------------------------------- #
# Arrival: physical receive against evidence and store-owned locations
# --------------------------------------------------------------------------- #


def receive_consignment(
    store: FreightStore,
    transport_state: Dict[str, Any],
    receiving_state: Dict[str, Any],
    consignment_id: str,
    *,
    quarantine_location: str,
) -> Dict[str, Any]:
    if consignment_id in receiving_state["consignments"]:
        raise TransportError(f"交运件 {consignment_id} 已由值班库收取")
    consignment = transport_state["consignments"][consignment_id]
    if consignment["status"] != "arrived":
        raise TransportError("交运件尚未抵达，值班库不能收货")
    if quarantine_location not in receiving_state["locations"]:
        raise TransportError(f"未知待验库位: {quarantine_location}")

    evaluation = evaluate_arrival(transport_state, consignment_id)
    location = receiving_state["locations"][quarantine_location]

    record: Dict[str, Any] = {
        "consignment_id": consignment_id,
        "instrument_type": consignment["instrument_type"],
        "quarantine_location": quarantine_location,
        "received_at": utc_now(),
        "bag_decisions": evaluation["bag_decisions"],
        "held": False,
    }

    # Store rule: the single required quarantine location being occupied by
    # another order changes physical collection. Nothing may be admitted or
    # signed for until the location is freed; bags stay sealed in quarantine.
    if location["occupied_by"] is not None:
        record["held"] = True
        record["hold_reason"] = (
            f"夜到件必须经过的唯一待验库位 {quarantine_location} 已被其他单 "
            f"{location['occupied_by']} 占用；按库房规则实物封存待验，不能假定直接签收"
        )
        for bag in consignment["bags"]:
            store.move_bag(bag["bag_id"], BAG_IN_TRANSIT, BAG_SEALED_HOLD,
                           src_consignment=consignment_id, dst_consignment=consignment_id)
            bag["status"] = BAG_SEALED_HOLD
            receiving_state["bags"][bag["bag_id"]] = {
                "bag_id": bag["bag_id"],
                "role": bag["role"],
                "approval_order_id": bag["approval_order_id"],
                "consignment_id": consignment_id,
                "status": BAG_SEALED_HOLD,
                "zone": BAG_SEALED_HOLD,
                "location": quarantine_location,
                "eligible_evidence": evaluation["bag_decisions"][bag["bag_id"]]["eligible"],
                "disposition": LOCATION_BLOCKED,
                "contract_id": None,
            }
        receiving_state["consignments"][consignment_id] = record
        _event(store, receiving_state, "arrival_blocked_by_location", record["hold_reason"],
               consignment_id=consignment_id, location_id=quarantine_location,
               occupied_by=location["occupied_by"],
               bag_ids=[b["bag_id"] for b in consignment["bags"]])
        store.save_receiving(receiving_state)
        store.save_transport(transport_state)
        return record

    # Location free: re-digest physical payloads, then admit or seal.
    for bag in consignment["bags"]:
        actual_digests = store.digest_bag(bag["bag_id"], BAG_IN_TRANSIT, consignment_id)
        if set_digest(actual_digests) != bag["digest"]:
            raise TransportError(f"实物袋 {bag['bag_id']} 到货摘要与交运件不一致，封存并中止收货")
        decision = evaluation["bag_decisions"][bag["bag_id"]]
        if decision["eligible"]:
            store.move_bag(bag["bag_id"], BAG_IN_TRANSIT, BAG_ADMITTED,
                           src_consignment=consignment_id, dst_consignment=consignment_id)
            bag["status"] = BAG_ADMITTED
            receiving_state["bags"][bag["bag_id"]] = {
                "bag_id": bag["bag_id"],
                "role": bag["role"],
                "approval_order_id": bag["approval_order_id"],
                "consignment_id": consignment_id,
                "status": BAG_ADMITTED,
                "zone": BAG_ADMITTED,
                "location": "installable-inventory",
                "eligible_evidence": True,
                "disposition": "admitted",
                "contract_id": None,
            }
        else:
            store.move_bag(bag["bag_id"], BAG_IN_TRANSIT, BAG_SEALED_HOLD,
                           src_consignment=consignment_id, dst_consignment=consignment_id)
            bag["status"] = BAG_SEALED_HOLD
            receiving_state["bags"][bag["bag_id"]] = {
                "bag_id": bag["bag_id"],
                "role": bag["role"],
                "approval_order_id": bag["approval_order_id"],
                "consignment_id": consignment_id,
                "status": BAG_SEALED_HOLD,
                "zone": BAG_SEALED_HOLD,
                "location": quarantine_location,
                "eligible_evidence": False,
                "disposition": "sealed_hold_witness_gap",
                "contract_id": None,
            }

    receiving_state["consignments"][consignment_id] = record
    admitted = [b for b, d in evaluation["bag_decisions"].items() if d["eligible"]]
    sealed = [b for b, d in evaluation["bag_decisions"].items() if not d["eligible"]]
    _event(store, receiving_state, "arrival_received",
           f"值班库按实物见证收货：{len(admitted)} 袋入场可装，{len(sealed)} 袋封存待验。",
           consignment_id=consignment_id, admitted=admitted, sealed=sealed)
    store.save_receiving(receiving_state)
    store.save_transport(transport_state)
    return record


def reprocess_after_location_release(
    store: FreightStore,
    transport_state: Dict[str, Any],
    receiving_state: Dict[str, Any],
    consignment_id: str,
) -> Dict[str, Any]:
    """Re-run the store rule once the blocked location is freed."""
    record = receiving_state["consignments"].get(consignment_id)
    if record is None or not record.get("held"):
        raise TransportError("该交运件没有待处理的库位占用封存")
    location = receiving_state["locations"][record["quarantine_location"]]
    if location["occupied_by"] is not None:
        raise TransportError(f"库位仍被 {location['occupied_by']} 占用，不能重新收取")

    evaluation = evaluate_arrival(transport_state, consignment_id)
    admitted: List[str] = []
    remain_sealed: List[str] = []
    for bag_id, decision in evaluation["bag_decisions"].items():
        bag_record = receiving_state["bags"][bag_id]
        if bag_record["disposition"] != LOCATION_BLOCKED:
            continue
        if decision["eligible"]:
            store.move_bag(bag_id, BAG_SEALED_HOLD, BAG_ADMITTED,
                           src_consignment=consignment_id, dst_consignment=consignment_id)
            bag_record.update(
                status=BAG_ADMITTED, zone=BAG_ADMITTED,
                location="installable-inventory", disposition="admitted",
                eligible_evidence=True,
            )
            for bag in transport_state["consignments"][consignment_id]["bags"]:
                if bag["bag_id"] == bag_id:
                    bag["status"] = BAG_ADMITTED
            admitted.append(bag_id)
        else:
            bag_record["disposition"] = "sealed_hold_witness_gap"
            remain_sealed.append(bag_id)

    record["held"] = False
    record.pop("hold_reason", None)
    _event(store, receiving_state, "arrival_reprocessed",
           f"库位释放后重新收取：{len(admitted)} 袋入场，{len(remain_sealed)} 袋因见证缺口继续封存。",
           consignment_id=consignment_id, admitted=admitted, remain_sealed=remain_sealed)
    store.save_receiving(receiving_state)
    store.save_transport(transport_state)
    return record


# --------------------------------------------------------------------------- #
# Contracts: candidate receipts, designation, installation, sign-off
# --------------------------------------------------------------------------- #


def book_contract(
    store: FreightStore,
    state: Dict[str, Any],
    *,
    contract_id: str,
    customer: str,
    machine_id: str,
    assembly_rule_id: str,
    expected_roles: List[str],
    note: str = "",
) -> Dict[str, Any]:
    if contract_id in state["contracts"]:
        raise TransportError(f"合同已登记: {contract_id}")
    rule = state["assembly_rules"].get(assembly_rule_id)
    if rule is None:
        raise TransportError(f"装配规则未登记: {assembly_rule_id}")
    if rule["machine_id"] != machine_id:
        raise TransportError("装配规则与目的机不匹配")
    if sorted(expected_roles) != rule["required_roles"]:
        raise TransportError(f"合同需求角色 {sorted(expected_roles)} 与实际批准规则 {rule['required_roles']} 不符")

    seq = int(state["next_contract_seq"])
    state["next_contract_seq"] = seq + 1
    receipt_no = f"CAND-{seq:04d}"
    contract = {
        "contract_id": contract_id,
        "candidate_receipt_no": receipt_no,
        "customer": customer,
        "machine_id": machine_id,
        "assembly_rule_id": assembly_rule_id,
        "required_roles": sorted(expected_roles),
        "status": CONTRACT_CANDIDATE,
        "bag_ids": [],
        "consignment_id": None,
        "candidate_locks_nothing": True,
        "note": note,
    }
    state["contracts"][contract_id] = contract
    _event(store, state, "contract_booked",
           f"合同 {contract_id} 取得候选回单 {receipt_no}；候选回单合法但不锁定任何底盘袋。",
           contract_id=contract_id, candidate_receipt_no=receipt_no, machine_id=machine_id)
    store.save_receiving(state)
    return contract


def _validate_assembly(state: Dict[str, Any], rule_id: str, bag_ids: List[str]) -> None:
    rule = state["assembly_rules"][rule_id]
    if len(bag_ids) != len(set(bag_ids)):
        raise TransportError("同一组合内袋号重复")
    roles = sorted(state["bags"][b]["role"] for b in bag_ids)
    if roles != rule["required_roles"]:
        raise TransportError(
            f"组装不满足实际批准规则 {rule_id}：需要角色 {rule['required_roles']}，实到角色 {roles}"
        )
    for bag_id in bag_ids:
        bag = state["bags"][bag_id]
        if not bag.get("eligible_evidence"):
            raise TransportError(f"袋 {bag_id} 没有完好运送见证，不能进入组装")


def designate_combination(
    store: FreightStore,
    transport_state: Dict[str, Any],
    state: Dict[str, Any],
    *,
    contract_id: str,
    consignment_id: str,
    bag_ids: List[str],
) -> Dict[str, Any]:
    """Designate a verified combination to one contract — only at the
    receiving store, after arrival evidence is known."""
    contract = state["contracts"].get(contract_id)
    if contract is None:
        raise TransportError(f"合同未登记: {contract_id}")
    if contract["status"] not in (CONTRACT_CANDIDATE, CONTRACT_TRIAL_FAILED):
        raise TransportError(f"合同 {contract_id} 状态 {contract['status']} 不能再指定组合")
    consignment = transport_state["consignments"][consignment_id]

    # Whole-box joint-responsibility instruments: if a combination was sealed
    # under joint responsibility for a named contract, later arrival-side
    # inspection — even if clean — gives no right to split the box away.
    seal_claim = consignment.get("seal_designation")
    is_joint_box = (
        consignment["instrument_type"] == BOX_JOINT_SEAL and seal_claim
    )
    if is_joint_box:
        if seal_claim.get("contract_id") != contract_id:
            raise TransportError(
                f"整箱封交件已按共同责任封给 {seal_claim.get('contract_id')}；"
                f"{contract_id} 即使审验没超标也无权拆走箱内底盘/内袋"
            )
        expected = sorted(seal_claim["bag_ids"])
        if sorted(bag_ids) != expected:
            raise TransportError("整箱责任组合必须是封交时登记的全箱袋集合")
    else:
        _validate_assembly(state, contract["assembly_rule_id"], bag_ids)

    # Every bag must be admissible and unreserved/unconsumed.
    for bag_id in bag_ids:
        bag = state["bags"][bag_id]
        if bag["consignment_id"] != consignment_id:
            raise TransportError(f"袋 {bag_id} 不属于交运件 {consignment_id}")
        if bag["status"] not in (BAG_ADMITTED,):
            raise TransportError(f"袋 {bag_id} 当前状态 {bag['status']}，不能被指定")

    contract["status"] = CONTRACT_DESIGNATED
    contract["bag_ids"] = sorted(bag_ids)
    contract["consignment_id"] = consignment_id
    contract["candidate_locks_nothing"] = False
    for bag_id in bag_ids:
        bag = state["bags"][bag_id]
        bag["status"] = BAG_RESERVED
        bag["zone"] = BAG_RESERVED
        bag["contract_id"] = contract_id
        bag["disposition"] = "reserved"
    _event(store, state, "combination_designated",
           f"到货席依据分袋/实物见证把组合 {sorted(bag_ids)} 指定给合同 {contract_id}；底盘此刻才被锁定。",
           contract_id=contract_id, consignment_id=consignment_id, bag_ids=sorted(bag_ids))
    store.save_receiving(state)
    return contract


def release_designation_after_failed_trial(
    store: FreightStore, state: Dict[str, Any], contract_id: str
) -> None:
    """A failed trial before sign-off frees the reservation (no bag consumed)."""
    contract = state["contracts"].get(contract_id)
    if contract is None or contract["status"] not in (CONTRACT_DESIGNATED, CONTRACT_INSTALLED):
        raise TransportError("只有已指定且未签收的合同能在试启失败后释放")
    for bag_id in contract["bag_ids"]:
        bag = state["bags"][bag_id]
        bag["status"] = BAG_ADMITTED
        bag["zone"] = BAG_ADMITTED
        bag["contract_id"] = None
        bag["disposition"] = "admitted"
    contract["status"] = CONTRACT_TRIAL_FAILED
    _event(store, state, "designation_released",
           f"合同 {contract_id} 目的机试启不合格且尚未签收，释放全部预留；底盘未被消耗，可另行指定。",
           contract_id=contract_id, bag_ids=contract["bag_ids"])
    store.save_receiving(state)


def check_release_note(
    state: Dict[str, Any],
    *,
    release_note_id: str,
    consignment_id: str,
    bag_ids: List[str],
    machine_id: str,
    contract_id: Optional[str] = None,
) -> None:
    """Gate used by the real install flow. Digest verification stays in the
    controller; this proves the physical bags are lawfully available."""
    if release_note_id in state["release_notes"]:
        raise TransportError(f"放行单已使用: {release_note_id}")
    if not bag_ids:
        raise TransportError("放行单必须列出实物袋")
    contract = None
    if contract_id is not None:
        contract = state["contracts"].get(contract_id)
        if contract is None:
            raise TransportError(f"合同未登记: {contract_id}")
        if contract["machine_id"] != machine_id:
            raise TransportError("合同目的机与安装单目的机不一致")
        if contract["status"] != CONTRACT_DESIGNATED:
            raise TransportError(f"合同 {contract_id} 尚未指定可装组合，不能开放行单")
        if sorted(contract["bag_ids"]) != sorted(bag_ids):
            raise TransportError("放行单袋集合与已指定组合不一致")
    for bag_id in bag_ids:
        bag = state["bags"].get(bag_id)
        if bag is None:
            raise TransportError(f"袋 {bag_id} 未在本值班库登记")
        if bag["consignment_id"] != consignment_id:
            raise TransportError(f"袋 {bag_id} 不属于交运件 {consignment_id}")
        if not bag.get("eligible_evidence") or bag["status"] == BAG_SEALED_HOLD:
            raise TransportError(f"袋 {bag_id} 见证不完整或处于封存，不能装机")
        if contract_id is None and bag["status"] in (BAG_RESERVED, BAG_CONSUMED):
            raise TransportError(f"袋 {bag_id} 已被 {bag.get('contract_id')} 预留/消耗")
        if contract_id is not None and bag.get("contract_id") != contract_id:
            raise TransportError(f"袋 {bag_id} 不属于合同 {contract_id}")
        if bag["status"] == BAG_CONSUMED:
            raise TransportError(f"袋 {bag_id} 已被实际消耗，禁止二次领用")


def register_installation(
    store: FreightStore, state: Dict[str, Any], *, release_note_id: str, contract_id: Optional[str],
    consignment_id: str, bag_ids: List[str], machine_id: str, order_id: str,
) -> None:
    state["release_notes"][release_note_id] = {
        "release_note_id": release_note_id,
        "contract_id": contract_id,
        "consignment_id": consignment_id,
        "bag_ids": sorted(bag_ids),
        "machine_id": machine_id,
        "order_id": order_id,
        "used": True,
    }
    for bag_id in bag_ids:
        bag = state["bags"][bag_id]
        bag["disposition"] = "installed_awaiting_trial"
        if contract_id is None:
            # Direct release without a named contract still reserves custody.
            bag["status"] = BAG_RESERVED
            bag["contract_id"] = f"RELEASE-{release_note_id}"
    if contract_id is not None:
        state["contracts"][contract_id]["status"] = CONTRACT_INSTALLED
        state["contracts"][contract_id]["order_id"] = order_id
    _event(store, state, "release_note_issued",
           f"值班库就 {len(bag_ids)} 袋开放行单 {release_note_id}，装机单 {order_id} 获准进入写槽。",
           release_note_id=release_note_id, contract_id=contract_id,
           consignment_id=consignment_id, bag_ids=sorted(bag_ids), machine_id=machine_id)
    store.save_receiving(state)


def signoff(
    store: FreightStore, state: Dict[str, Any], *, release_note_id: str,
) -> Dict[str, Any]:
    note = state["release_notes"].get(release_note_id)
    if note is None:
        raise TransportError(f"放行单不存在: {release_note_id}")
    bag_ids = note["bag_ids"]
    for bag_id in bag_ids:
        bag = state["bags"][bag_id]
        bag["status"] = BAG_CONSUMED
        bag["zone"] = BAG_CONSUMED
        bag["disposition"] = "consumed_after_trial"
    contract_id = note.get("contract_id")
    if contract_id:
        contract = state["contracts"][contract_id]
        contract["status"] = CONTRACT_SIGNED_OFF
        contract["signed_off_at"] = utc_now()
    _event(store, state, "signed_off",
           f"实际装机与试启合格后签收：{len(bag_ids)} 袋被消耗，底盘不得再供第二方领用。",
           release_note_id=release_note_id, contract_id=contract_id, bag_ids=bag_ids)
    store.save_receiving(state)
    return note


def void_contract(store: FreightStore, state: Dict[str, Any], contract_id: str, *, reason: str) -> None:
    contract = state["contracts"].get(contract_id)
    if contract is None:
        raise TransportError(f"合同未登记: {contract_id}")
    if contract["status"] == CONTRACT_SIGNED_OFF:
        raise TransportError(
            "已签收合同不可抹除：不能靠事后删除合同让已用底盘供第二方再领"
        )
    if contract["status"] == CONTRACT_DESIGNATED or contract["status"] == CONTRACT_INSTALLED:
        for bag_id in contract["bag_ids"]:
            bag = state["bags"][bag_id]
            if bag["status"] == BAG_CONSUMED:
                raise TransportError("合同内袋已实际消耗，不能作废")
            bag["status"] = BAG_ADMITTED
            bag["zone"] = BAG_ADMITTED
            bag["contract_id"] = None
            bag["disposition"] = "admitted"
    contract["status"] = CONTRACT_VOID
    contract["void_reason"] = reason
    _event(store, state, "contract_void",
           f"合同 {contract_id} 在签收前作废（原因：{reason}）；已签收合同永远不会出现此事件。",
           contract_id=contract_id)
    store.save_receiving(state)


def physical_inventory(state: Dict[str, Any]) -> Dict[str, Any]:
    """Count physical bags by zone/status for a real stocktake."""
    counts: Dict[str, int] = {}
    by_zone: Dict[str, List[str]] = {}
    for bag_id, bag in sorted(state["bags"].items()):
        counts[bag["status"]] = counts.get(bag["status"], 0) + 1
        by_zone.setdefault(bag["status"], []).append(bag_id)
    return {
        "total_bags": len(state["bags"]),
        "counts_by_status": counts,
        "bags_by_status": by_zone,
        "locations": {lid: loc["occupied_by"] for lid, loc in state["locations"].items()},
    }
