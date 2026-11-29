"""旧签单承认与阅档室交付（模拟）。

维护员退休后，馆方仍要兑现其任内签下的窄范围读档工作单。本模块把这件事拆成
几个互相独立的判断，任何一项都不能被"原纸上的签名"替代：

1. **任职范围**：签发那一班，签发人是否在职、是否落在其工作范围（操作类型、档案
   号段、机器、代次、班点上限）内；范围可事后收窄，收窄后原先的承认会按当前范围
   重新计算。
2. **真实开机**：签发时点及之前，该终端是否真的以该代次运行过（真实的签名开机
   回执）。写槽、切换、纸面记录都不等于那一班真的开着。
3. **现场操作 / 柜台受理**：该读档操作是否有当场受理记录（``field-ops-v5`` 现场
   操作，或柜台补登的受理记录）。

三者齐备且都在范围内，旧单才是"当时已受理"（``accepted_at_time``）；缺开机或缺
受理记录是"材料欠证"（``material_insufficient``）；退休后/入职前签发、在范围外
签发、或在新台上以第六代重发同内容，则是"根本越权"（``ultra_vires``）。

阅档室自己另有一套交付依据：**持单委托**与**已兑记录**。承认合法不等于能交件，
交件还要求委托仍有效且从未兑过。要停掉一张合法旧单的交付，只需撤回现任阅档室
的当事人委托，窗口就不再交件，而旧单的合法性记录保持不变。

本模块还建模两种互斥的档案服务：**上门见证**（退休日前逐单把授权与签发事实迁入
新名录，旧验核档随换班清理）与**受控阅验**（在原档留存期限内、凭完整原档判定晚
来的单）。临时租约只有一套设备，即时清理与保留原档互斥；拆抄出去的散页不能当作
原档核出持单人的当年授权，也不能在清理时充作后备。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple

from .errors import StateError
from .store import Store, add_event, utc_now

# 维修岗可查的三种结论。
ACCEPTED = "accepted_at_time"
INSUFFICIENT = "material_insufficient"
ULTRA = "ultra_vires"

VERDICT_LABELS = {
    ACCEPTED: "当时已受理",
    INSUFFICIENT: "材料欠证",
    ULTRA: "根本越权",
}

# 原档状态。
VOLUME_INTACT = "intact"
VOLUME_SPLIT = "split"
VOLUME_PURGED = "purged"

# 两种只能租一家、互斥的档案服务。
SERVICE_WITNESS = "witness"
SERVICE_CONTROLLED = "controlled"

DEFAULT_VOLUME = "VOL-1"


# --------------------------------------------------------------------------- #
# 持久化骨架与通用小工具
# --------------------------------------------------------------------------- #
def ensure_archive(state: Dict[str, Any]) -> Dict[str, Any]:
    """确保 ``state["archive"]`` 下所有容器存在（幂等）。"""
    arch = state.setdefault("archive", {})
    arch.setdefault("volume_id", DEFAULT_VOLUME)
    arch.setdefault("volume", {"status": VOLUME_INTACT, "contents": [], "delivered_to": None})
    arch.setdefault("maintainers", {})
    arch.setdefault("orders", {})
    arch.setdefault("receipts", {})

    rr = arch.setdefault("reading_room", {})
    rr.setdefault("counter_records", [])
    rr.setdefault("delegations", {})
    rr.setdefault("redemptions", [])
    rr.setdefault("redemption_index", {})

    services = arch.setdefault("services", {})
    services.setdefault("selected", None)
    services.setdefault("lease_holder", None)
    services.setdefault("permanent_purge_promise", False)
    services.setdefault("indefinite_retention_promise", False)
    services.setdefault("retained_copies", [])
    services.setdefault(
        "witness",
        {
            "booked": False,
            "holder": None,
            "booked_for_shift": None,
            "migrated": [],
            "old_archive": "intact",
            "cleaned_at_shift": None,
        },
    )
    services.setdefault("controlled", {"retention_until_shift": None})
    return arch


def _event(
    store: Optional[Store], state: Dict[str, Any], kind: str, message: str, **details: Any
) -> Dict[str, Any]:
    if store is not None:
        return add_event(store, state, kind, message, **details)
    seq = int(state.get("next_event_seq", 1))
    event = {
        "seq": seq,
        "at": utc_now(),
        "shift": int(state.get("clock", {}).get("shift", 0)),
        "kind": kind,
        "machine": details.get("machine_id"),
        "message": message,
        "details": details,
    }
    state["next_event_seq"] = seq + 1
    state.setdefault("events", []).append(event)
    return event


def _machine(state: Dict[str, Any], machine_id: str) -> Optional[Dict[str, Any]]:
    return (state.get("machines") or {}).get(machine_id)


def _current_shift(state: Dict[str, Any]) -> int:
    return int(state.get("clock", {}).get("shift", 0))


def _order(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    arch = ensure_archive(state)
    try:
        return arch["orders"][order_id]
    except KeyError as exc:
        raise StateError(f"未知旧单号: {order_id}") from exc


def _maintainer(state: Dict[str, Any], employee_id: str) -> Dict[str, Any]:
    arch = ensure_archive(state)
    try:
        return arch["maintainers"][employee_id]
    except KeyError as exc:
        raise StateError(f"未知维护员: {employee_id}") from exc


def _scope_failures(scope: Dict[str, Any], order: Dict[str, Any]) -> List[Tuple[str, str]]:
    """返回 (代码, 说明) 列表；空列表表示完全落在当前工作范围内。"""
    fails: List[Tuple[str, str]] = []

    ops = scope.get("operations")
    if ops is not None and order["operation"] not in ops:
        fails.append(("scope_operation", f"操作类型 {order['operation']!r} 不在任职范围内"))

    cards = scope.get("cards")
    prefixes = scope.get("card_prefixes")
    if cards is not None or prefixes is not None:
        card = order.get("card", "")
        ok = (cards is not None and card in cards) or (
            prefixes is not None and any(card.startswith(p) for p in prefixes)
        )
        if not ok:
            fails.append(("scope_card", f"档案号 {card!r} 不在任职号段内"))

    machines = scope.get("machines")
    if machines is not None and order["machine"] not in machines:
        fails.append(("scope_machine", f"机器 {order['machine']!r} 不在任职范围内"))

    gens = scope.get("generations")
    if gens is not None and int(order["generation"]) not in gens:
        fails.append(("scope_generation", f"代次 {order['generation']} 不在任职范围内"))

    max_shift = scope.get("max_shift")
    if max_shift is not None and int(order["shift"]) > int(max_shift):
        fails.append(("scope_shift", f"签发班点 {order['shift']} 晚于任职范围上限 {max_shift}"))

    return fails


def _boot_receipt(state: Dict[str, Any], order: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """找签发时点及之前、该机该代次的真实签名开机回执。"""
    m = _machine(state, order["machine"])
    if not m:
        return None
    best: Optional[Dict[str, Any]] = None
    for receipt in m.get("receipts", []):
        if receipt.get("result") != "pass":
            continue
        if int(receipt.get("generation", -1)) != int(order["generation"]):
            continue
        if int(receipt.get("shift", -1)) > int(order["shift"]):
            continue
        if best is None or int(receipt.get("shift", -1)) >= int(best.get("shift", -1)):
            best = receipt
    return best


def _acceptance_records(state: Dict[str, Any], order: Dict[str, Any]) -> List[Dict[str, Any]]:
    """在真实现场操作记录与柜台受理记录中找匹配的当时受理凭据。"""
    found: List[Dict[str, Any]] = []
    machine = _machine(state, order["machine"])
    if machine:
        for op in machine.get("field_operations", []):
            text = str(op.get("operation", ""))
            if (
                int(op.get("shift", -1)) == int(order["shift"])
                and order["operation"] in text
                and order.get("card", "") in text
            ):
                found.append(
                    {
                        "source": "field_operation",
                        "shift": op["shift"],
                        "operator": op.get("operator"),
                        "contract": op.get("contract"),
                        "operation": text,
                    }
                )
    rr = ensure_archive(state)["reading_room"]
    for record in rr.get("counter_records", []):
        if record.get("machine") != order["machine"]:
            continue
        if int(record.get("shift", -1)) != int(order["shift"]):
            continue
        if record.get("operation") != order["operation"]:
            continue
        if record.get("card") != order.get("card"):
            continue
        if record.get("order_id") not in (None, order["order_id"]):
            continue
        found.append(
            {
                "source": "counter",
                "record_id": record.get("record_id"),
                "shift": record["shift"],
                "operator": record.get("operator"),
                "operation": record["operation"],
                "card": record.get("card"),
            }
        )
    return found


def _authorization_sources(state: Dict[str, Any], order: Dict[str, Any]) -> List[str]:
    """授权事实可查的来源：迁入见证名录，和/或原档完整可读。"""
    arch = ensure_archive(state)
    sources: List[str] = []
    witness = arch["services"]["witness"]
    if order["order_id"] in witness.get("migrated", []):
        sources.append("witness_registry")
    if arch["volume"].get("status") == VOLUME_INTACT:
        sources.append("original_volume")
    return sources


# --------------------------------------------------------------------------- #
# 登记：维护员、范围、旧单、柜台受理
# --------------------------------------------------------------------------- #
def add_maintainer(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    employee_id: str,
    name: str,
    hired_shift: int,
    retired_shift: int,
    scope: Dict[str, Any],
    by: str = "curator",
) -> Dict[str, Any]:
    arch = ensure_archive(state)
    if employee_id in arch["maintainers"]:
        raise StateError(f"维护员已存在: {employee_id}")
    record = {
        "employee_id": employee_id,
        "name": name,
        "hired_shift": int(hired_shift),
        "retired_shift": int(retired_shift),
        "scope": dict(scope),
        "scope_history": [
            {"at": utc_now(), "by": by, "reason": "初始任职范围", "scope": dict(scope)}
        ],
    }
    arch["maintainers"][employee_id] = record
    _event(
        store,
        state,
        "archive_maintainer_added",
        f"登记维护员 {name}（{employee_id}）：任职班 {hired_shift}–{retired_shift - 1}，"
        f"退休日班 {retired_shift}，当日起不得再签。",
        employee_id=employee_id,
    )
    return record


def set_scope(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    employee_id: str,
    scope: Dict[str, Any],
    by: str,
    reason: str,
) -> Dict[str, Any]:
    """替换当前生效的工作范围；历史范围保留，用于解释承认为何变化。"""
    m = _maintainer(state, employee_id)
    m["scope"] = dict(scope)
    m.setdefault("scope_history", []).append(
        {"at": utc_now(), "by": by, "reason": reason, "scope": dict(scope)}
    )
    _event(
        store,
        state,
        "archive_scope_changed",
        f"维护员 {m['name']} 的工作范围被 {by} 调整：{reason}",
        employee_id=employee_id,
    )
    return m["scope"]


def add_work_order(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    order_id: str,
    maintainer_id: str,
    machine: str,
    shift: int,
    generation: int,
    operation: str,
    card: str,
    signature_mark: str = "甲",
    origin: str = "paper",
) -> Dict[str, Any]:
    """登记一张旧工作单。

    ``signature_mark`` 只记录原纸上写着的名字，**不作为证明**。
    ``origin="new_terminal_resend"`` 表示甲在新台以第六代重发的同内容单据。
    """
    arch = ensure_archive(state)
    if order_id in arch["orders"]:
        raise StateError(f"旧单号已存在: {order_id}")
    record = {
        "order_id": order_id,
        "maintainer": maintainer_id,
        "machine": machine,
        "shift": int(shift),
        "generation": int(generation),
        "operation": operation,
        "card": card,
        "claimed_signer": signature_mark,
        "origin": origin,
        "legal_status": "unknown",
        "recognition": None,
        "delivery": {
            "redeemed": False,
            "redeemed_by": None,
            "delegation_id": None,
            "retained": False,
        },
    }
    arch["orders"][order_id] = record
    if origin == "paper" and card not in arch["volume"].setdefault("contents", []):
        arch["volume"]["contents"].append(card)
    _event(
        store,
        state,
        "archive_order_registered",
        f"登记旧单 {order_id}（纸面签名={signature_mark}，来源={origin}）；签名不当作证明。",
        order_id=order_id,
        machine_id=machine,
    )
    return record


def add_counter_record(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    record_id: str,
    machine: str,
    shift: int,
    operation: str,
    card: str,
    operator: str,
    order_id: Optional[str] = None,
) -> Dict[str, Any]:
    """用实际柜台补登一笔"当时已受理"记录（真实的受理凭据）。"""
    arch = ensure_archive(state)
    rr = arch["reading_room"]
    for existing in rr["counter_records"]:
        if existing.get("record_id") == record_id:
            raise StateError(f"柜台受理记录已存在: {record_id}")
    record = {
        "record_id": record_id,
        "machine": machine,
        "shift": int(shift),
        "operation": operation,
        "card": card,
        "operator": operator,
        "order_id": order_id,
        "at": utc_now(),
    }
    rr["counter_records"].append(record)
    _event(
        store,
        state,
        "archive_counter_record",
        f"柜台补登受理记录 {record_id}：{machine} 第{shift}班 {operation} {card}（{operator}）。",
        machine_id=machine,
        order_id=order_id,
    )
    return record


# === END PART 1 ===


# --------------------------------------------------------------------------- #
# 承认：任职范围 × 真实开机 × 现场受理，且授权事实可查
# --------------------------------------------------------------------------- #
def recognize(
    store: Optional[Store], state: Dict[str, Any], order_id: str
) -> Dict[str, Any]:
    """按当前事实与当前任职范围重新判定一张旧单。

    判定顺序（先事实，后材料）：

    1. 新台重发（``origin=new_terminal_resend``）—— 不是旧单，根本越权；
    2. 签发班点不在任职期（退休日当天起不得再签，或早于入职）—— 根本越权；
    3. 授权事实不可查（原档已清理且未迁入名录）—— 材料欠证，无法补验；
    4. 当前任职范围不收该操作/号段/机器/代次/班点 —— 根本越权；
    5. 签发时点及之前没有该机该代次的真实签名开机回执 —— 材料欠证；
    6. 没有当场受理记录（现场操作或柜台补登）—— 材料欠证；
    7. 以上皆过 —— 当时已受理。
    """
    order = _order(state, order_id)
    m = _maintainer(state, order["maintainer"])
    shift = int(order["shift"])
    ultra: List[Dict[str, str]] = []
    insufficient: List[Dict[str, str]] = []

    employment = {
        "hired_shift": int(m["hired_shift"]),
        "retired_shift": int(m["retired_shift"]),
        "signing_shift": shift,
        "employed_at_signing": int(m["hired_shift"]) <= shift < int(m["retired_shift"]),
    }

    if order.get("origin") == "new_terminal_resend":
        ultra.append(
            {
                "code": "new_terminal_resend",
                "detail": "甲在新台以第六代重发的同内容单据，不是原纸旧单，不得按旧单兑现",
            }
        )

    if shift >= int(m["retired_shift"]):
        ultra.append(
            {
                "code": "signed_after_retirement",
                "detail": f"退休日班 {m['retired_shift']} 当日起不得再签；该单班点 {shift} 在退休之后",
            }
        )
    elif shift < int(m["hired_shift"]):
        ultra.append(
            {
                "code": "signed_before_hire",
                "detail": f"该单班点 {shift} 早于入职班 {m['hired_shift']}",
            }
        )

    auth_sources = _authorization_sources(state, order)
    scope = m.get("scope", {}) or {}
    # 任职范围是独立登记的事实，即使原档已清理也照样复核：范围收窄后原先的承认随之改变。
    scope_failures = _scope_failures(scope, order)
    for code, detail in scope_failures:
        ultra.append({"code": code, "detail": detail})

    boot = _boot_receipt(state, order)
    acceptance = _acceptance_records(state, order)

    if not auth_sources:
        insufficient.append(
            {
                "code": "authorization_unavailable",
                "detail": "原档已清理且该纸单未在见证日迁入名录；拆抄散页不能核出当年授权，无法补验",
            }
        )
    if boot is None:
        insufficient.append(
            {
                "code": "no_real_boot_receipt",
                "detail": f"签发班点 {shift} 及之前，{order['machine']} 没有第 {order['generation']} 代的真实签名开机回执",
            }
        )
    if not acceptance:
        insufficient.append(
            {
                "code": "no_acceptance_record",
                "detail": f"第 {shift} 班没有该操作/档案号的现场操作或柜台受理记录",
            }
        )

    # 结论优先级：越权 > 欠证 > 当时已受理。
    if ultra:
        verdict = ULTRA
        reasons = ultra + insufficient
    elif insufficient:
        verdict = INSUFFICIENT
        reasons = insufficient
    else:
        verdict = ACCEPTED
        reasons = []

    result = {
        "order_id": order_id,
        "verdict": verdict,
        "label": VERDICT_LABELS[verdict],
        "reasons": reasons,
        "evidence": {
            "claimed_signer": order.get("claimed_signer"),
            "signature_is_proof": False,
            "employment": employment,
            "authorization_sources": auth_sources,
            "scope": {"scope": scope, "failures": [c for c, _ in scope_failures]},
            "boot_receipt": None if boot is None else boot.get("receipt_id"),
            "boot_receipt_shift": None if boot is None else boot.get("shift"),
            "acceptance_records": acceptance,
        },
        "computed_at_shift": _current_shift(state),
    }

    previous = (order.get("recognition") or {}).get("verdict")
    order["recognition"] = result
    order["legal_status"] = verdict
    if previous != verdict:
        order.setdefault("recognition_history", []).append(
            {
                "at": utc_now(),
                "shift": _current_shift(state),
                "from": previous,
                "to": verdict,
                "reasons": [r["code"] for r in reasons],
            }
        )
        _event(
            store,
            state,
            "archive_recognition",
            f"旧单 {order_id} 承认结论：{VERDICT_LABELS[verdict]}"
            + (f"（{', '.join(r['code'] for r in reasons)}）" if reasons else ""),
            order_id=order_id,
            machine_id=order.get("machine"),
        )
    return result


# --------------------------------------------------------------------------- #
# 阅档室交付：持单委托 + 已兑记录，独立于承认
# --------------------------------------------------------------------------- #
def issue_delegation(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    delegation_id: str,
    order_id: str,
    party: str,
    holder: str,
    by: str = "reading-room",
) -> Dict[str, Any]:
    """阅档室向某当事人签发持单委托（交件资格），与旧单合法性相互独立。"""
    _order(state, order_id)
    rr = ensure_archive(state)["reading_room"]
    if delegation_id in rr["delegations"]:
        raise StateError(f"持单委托已存在: {delegation_id}")
    record = {
        "delegation_id": delegation_id,
        "order_id": order_id,
        "party": party,
        "holder": holder,
        "active": True,
        "issued_shift": _current_shift(state),
        "issued_by": by,
        "revoked": False,
        "revoked_by": None,
        "revoked_reason": None,
    }
    rr["delegations"][delegation_id] = record
    _event(
        store,
        state,
        "archive_delegation_issued",
        f"阅档室向当事人 {party} 签发持单委托 {delegation_id}（单 {order_id}，持单人 {holder}）。",
        order_id=order_id,
    )
    return record


def revoke_delegation(
    store: Optional[Store],
    state: Dict[str, Any],
    delegation_id: str,
    *,
    by: str,
    reason: str,
) -> Dict[str, Any]:
    """撤回现任当事人的持单委托：窗口不再交件，但旧单合法性记录不变。"""
    rr = ensure_archive(state)["reading_room"]
    try:
        record = rr["delegations"][delegation_id]
    except KeyError as exc:
        raise StateError(f"未知持单委托: {delegation_id}") from exc
    record["active"] = False
    record["revoked"] = True
    record["revoked_by"] = by
    record["revoked_reason"] = reason
    _event(
        store,
        state,
        "archive_delegation_revoked",
        f"撤回持单委托 {delegation_id}（当事人 {record['party']}）：{reason}。窗口不再交件。",
        order_id=record["order_id"],
    )
    return record


def _active_delegation(state: Dict[str, Any], order_id: str) -> Optional[Dict[str, Any]]:
    rr = ensure_archive(state)["reading_room"]
    for record in rr["delegations"].values():
        if record.get("order_id") == order_id and record.get("active"):
            return record
    return None


def deliver(
    store: Optional[Store],
    state: Dict[str, Any],
    order_id: str,
    *,
    by: str,
    delegation_id: Optional[str] = None,
) -> Dict[str, Any]:
    """阅档室按自己的持单委托与已兑记录办理实际交付。

    交付需同时满足：旧单被承认为合法（``accepted_at_time``）、有仍有效的持单
    委托、且从未兑过。仅凭原纸签名不能交件。
    """
    order = _order(state, order_id)
    rr = ensure_archive(state)["reading_room"]

    # Always re-judge against current facts and current scope: legality is the gate,
    # so a scope narrowing or cleanup since the last query must be able to stop delivery.
    recognize(store, state, order_id)
    order = _order(state, order_id)
    if order.get("legal_status") != ACCEPTED:
        raise StateError(
            f"旧单 {order_id} 当前结论为 {VERDICT_LABELS.get(order['legal_status'], order['legal_status'])}，阅档室不得交件"
        )

    if order["delivery"].get("redeemed"):
        raise StateError(f"旧单 {order_id} 已经兑过，不能重复交件")

    delegation = rr["delegations"].get(delegation_id) if delegation_id else _active_delegation(state, order_id)
    if delegation is None or not delegation.get("active") or delegation.get("order_id") != order_id:
        raise StateError(f"旧单 {order_id} 没有仍有效的持单委托，窗口不交件")

    redemption_id = f"RED-{order_id}-{len(rr['redemptions']) + 1:03d}"
    redemption = {
        "redemption_id": redemption_id,
        "order_id": order_id,
        "delegation_id": delegation["delegation_id"],
        "party": delegation["party"],
        "delivered_by": by,
        "shift": _current_shift(state),
        "at": utc_now(),
    }
    rr["redemptions"].append(redemption)
    rr["redemption_index"][order_id] = redemption_id
    order["delivery"].update(
        {
            "redeemed": True,
            "redeemed_by": by,
            "delegation_id": delegation["delegation_id"],
            "redemption_id": redemption_id,
        }
    )
    _event(
        store,
        state,
        "archive_delivery",
        f"阅档室按委托 {delegation['delegation_id']} 向 {delegation['party']} 交付旧单 {order_id}；出件人 {by}。",
        order_id=order_id,
    )
    return redemption


def query_order(
    store: Optional[Store], state: Dict[str, Any], order_id: str
) -> Dict[str, Any]:
    """重开一张旧单：可查受理依据、出件人、是否已经兑过。"""
    order = _order(state, order_id)
    rr = ensure_archive(state)["reading_room"]
    result = recognize(store, state, order_id)
    evidence = result["evidence"]
    delegation = None
    if order["delivery"].get("delegation_id"):
        delegation = rr["delegations"].get(order["delivery"]["delegation_id"])
    redemption_id = rr["redemption_index"].get(order_id)
    redemption = None
    if redemption_id:
        for red in rr["redemptions"]:
            if red["redemption_id"] == redemption_id:
                redemption = red
                break
    return {
        "order_id": order_id,
        "verdict": result["verdict"],
        "label": result["label"],
        "reasons": result["reasons"],
        "acceptance_basis": evidence["acceptance_records"],
        "authorization_sources": evidence["authorization_sources"],
        "boot_receipt": evidence["boot_receipt"],
        "claimed_signer": evidence["claimed_signer"],
        "signature_is_proof": False,
        "delivered": bool(order["delivery"].get("redeemed")),
        "delivered_by": order["delivery"].get("redeemed_by"),
        "redeemed": bool(order["delivery"].get("redeemed")),
        "redeemed_at_shift": None if redemption is None else redemption["shift"],
        "redemption_id": redemption_id,
        "delegation": None
        if delegation is None
        else {
            "delegation_id": delegation["delegation_id"],
            "party": delegation["party"],
            "active": delegation["active"],
            "revoked": delegation["revoked"],
        },
    }


# === END PART 2 ===


# --------------------------------------------------------------------------- #
# 两种档案服务：只能租一家；临时租约只有一套设备
# --------------------------------------------------------------------------- #
def _services(state: Dict[str, Any]) -> Dict[str, Any]:
    return ensure_archive(state)["services"]


def _require_service(state: Dict[str, Any], service: str) -> Dict[str, Any]:
    svc = _services(state)
    if svc.get("selected") != service:
        raise StateError(f"当前未租用 {service} 档案服务；已选 {svc.get('selected')}")
    return svc


def select_service(
    store: Optional[Store],
    state: Dict[str, Any],
    service: str,
    *,
    lease_holder: str,
    by: str,
) -> Dict[str, Any]:
    """馆里只能租一家设备档案服务；一家租约只有一套设备。"""
    if service not in (SERVICE_WITNESS, SERVICE_CONTROLLED):
        raise StateError(f"未知档案服务: {service}")
    svc = _services(state)
    current = svc.get("selected")
    if current and current != service:
        raise StateError(
            f"已租用 {current} 服务，不能再租 {service}；同一租约只有一套档案设备"
        )
    svc["selected"] = service
    svc["lease_holder"] = lease_holder
    _event(
        store,
        state,
        "archive_service_selected",
        f"租用 {service} 档案服务（租约持有人 {lease_holder}）。",
    )
    return svc


def book_witness(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    holder: str,
    for_shift: int,
    by: str,
) -> Dict[str, Any]:
    """预约退休日的上门见证。预约本身不迁移任何授权。"""
    svc = _services(state)
    witness = svc["witness"]
    witness["booked"] = True
    witness["holder"] = holder
    witness["booked_for_shift"] = int(for_shift)
    _event(
        store,
        state,
        "archive_witness_booked",
        f"{holder} 预约第 {for_shift} 班上门见证（退休日当天整体交还与清理）。",
    )
    return witness


def witness_migrate(
    store: Optional[Store],
    state: Dict[str, Any],
    order_ids: List[str],
    *,
    by: str,
) -> List[str]:
    """退休日前逐单把当时的授权与签发事实迁到新名录。

    只有被逐单登记迁移的单，日后才能凭新名录核授权；未露面的纸单即使在本卷里，
    清理后也不能补验。迁移要求原档完整（未被拆散）。
    """
    arch = ensure_archive(state)
    svc = _services(state)
    witness = svc["witness"]
    if arch["volume"].get("status") != VOLUME_INTACT:
        raise StateError("原档已拆散或清理，无法再逐单迁移授权")
    if not witness.get("booked") and svc.get("selected") != SERVICE_WITNESS:
        raise StateError("尚未预约或租用上门见证服务")
    migrated: List[str] = []
    for order_id in order_ids:
        order = _order(state, order_id)
        if order["order_id"] not in witness["migrated"]:
            witness["migrated"].append(order["order_id"])
        order["authorization_source"] = "witness_registry"
        migrated.append(order["order_id"])
    _event(
        store,
        state,
        "archive_witness_migrated",
        f"上门见证逐单迁移授权到新名录：{', '.join(migrated) or '（无）'}。",
    )
    return migrated


def set_purge_promise(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    permanent: bool,
    by: str,
) -> Dict[str, Any]:
    """库房承诺永久清除原档。与"留到任意持单者归来"的无限期留档互斥。"""
    svc = _services(state)
    if permanent and svc.get("indefinite_retention_promise"):
        raise StateError("库房已按无限期留档承诺保留原档，不能同时作出永久清除承诺")
    svc["permanent_purge_promise"] = bool(permanent)
    _event(
        store,
        state,
        "archive_purge_promise",
        f"库房{'作出' if permanent else '撤销'}永久清除承诺。",
    )
    return svc


def set_indefinite_retention(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    enabled: bool,
    by: str,
) -> Dict[str, Any]:
    """把原档无限期留到任意持单者归来。与永久清除承诺互斥。"""
    svc = _services(state)
    if enabled and svc.get("permanent_purge_promise"):
        raise StateError("库房已受永久清除约，不能把同一原档无限期留到任意持单者归来")
    svc["indefinite_retention_promise"] = bool(enabled)
    _event(
        store,
        state,
        "archive_indefinite_retention",
        f"库房{'开启' if enabled else '关闭'}无限期留档。",
    )
    return svc


def split_volume(
    store: Optional[Store], state: Dict[str, Any], *, by: str
) -> Dict[str, Any]:
    """把完整档册拆抄成散页。散页不能当作原档核出持单人的当年授权。"""
    arch = ensure_archive(state)
    arch["volume"]["status"] = VOLUME_SPLIT
    _event(
        store,
        state,
        "archive_volume_split",
        f"原档册被 {by} 拆抄成散页；散页不能核出当年授权。",
    )
    return arch["volume"]


def witness_cleanup(
    store: Optional[Store],
    state: Dict[str, Any],
    *,
    by: str,
    immediate: bool = False,
    retain_backup: bool = False,
    permit_retention_until: Optional[int] = None,
) -> Dict[str, Any]:
    """换班清理旧验核档。

    - ``immediate=True`` 要求当天完成整体交还与清理；
    - 临时租约只有一套设备：``immediate`` 时不得保留这份旧档册作后备；
    - 若同时许可留档（``permit_retention_until``），则原档保留到该班点，供受控
      阅验判定晚来的单；否则按承诺清理，之后只能凭已迁入的新名录核授权。
    """
    arch = ensure_archive(state)
    svc = _services(state)
    witness = svc["witness"]
    if immediate and retain_backup:
        raise StateError("只有一套档案设备：选择即时清理时不得保留这份旧档册作后备")

    if permit_retention_until is not None:
        if svc.get("permanent_purge_promise"):
            raise StateError("库房已受永久清除约，不能同时许可留档")
        arch["volume"]["status"] = VOLUME_INTACT
        svc["controlled"]["retention_until_shift"] = int(permit_retention_until)
        witness["old_archive"] = "retained"
        outcome = "retained"
    else:
        arch["volume"]["status"] = VOLUME_PURGED
        witness["old_archive"] = "purged"
        outcome = "purged"

    witness["cleaned_at_shift"] = _current_shift(state)
    _event(
        store,
        state,
        "archive_witness_cleanup",
        f"上门见证换班清理完成：旧验核档 {outcome}"
        + (
            f"，原档保留到第 {permit_retention_until} 班供受控阅验"
            if outcome == "retained"
            else "，未露面的纸单不能再凭已清理档案补验"
        )
        + "。",
    )
    return {"outcome": outcome, "volume_status": arch["volume"]["status"]}


def controlled_verify(
    store: Optional[Store], state: Dict[str, Any], order_id: str
) -> Dict[str, Any]:
    """受控阅验：在授权与留存期限内，凭完整原档判定晚来的单。"""
    svc = _require_service(state, SERVICE_CONTROLLED)
    arch = ensure_archive(state)

    if svc.get("permanent_purge_promise"):
        raise StateError("库房已受永久清除约，不能既清除又保留原档供受控阅验")
    status = arch["volume"].get("status")
    if status == VOLUME_PURGED:
        raise StateError("原档已清理，受控阅验无从核出签发时人的权限")
    if status == VOLUME_SPLIT:
        raise StateError("原档册已被拆抄成散页，散页不能核出持单人的当年授权")
    retention_until = svc["controlled"].get("retention_until_shift")
    if retention_until is None:
        raise StateError("受控阅验未设定原档留存期限")
    if _current_shift(state) > int(retention_until):
        raise StateError(
            f"已超出原档留存期限（第 {retention_until} 班），晚来的单不能在受控场补验"
        )
    return recognize(store, state, order_id)


# --------------------------------------------------------------------------- #
# 承认凭证 / 可查回单
# --------------------------------------------------------------------------- #
def _receipt_secret(state: Dict[str, Any]) -> str:
    import secrets

    arch = ensure_archive(state)
    if "receipt_secret" not in arch:
        arch["receipt_secret"] = secrets.token_hex(32)
    return arch["receipt_secret"]


def issue_recognition_credential(
    store: Optional[Store],
    state: Dict[str, Any],
    order_id: str,
    *,
    by: str = "archive",
) -> Dict[str, Any]:
    """为一张"当时已受理"的旧单出具签名承认凭证，供接班交接。

    凭证只承载可复核的事实：结论、授权来源、开机回执号、受理记录、任职范围。
    原纸签名 ``claimed_signer`` 以 ``is_proof=False`` 明确标出，不参与结论。
    """
    result = recognize(store, state, order_id)
    if result["verdict"] != ACCEPTED:
        raise StateError(
            f"旧单 {order_id} 结论为 {VERDICT_LABELS[result['verdict']]}，不能出具承认凭证"
        )
    from .security import canonical_json, sha256_bytes, sign_payload

    receipt_id = f"REC-{order_id}"
    arch = ensure_archive(state)
    existing = arch["receipts"].get(receipt_id)
    if existing:
        return existing

    payload = {
        "schema": "museum-archive-recognition/v1",
        "receipt_id": receipt_id,
        "order_id": order_id,
        "verdict": result["verdict"],
        "evidence": result["evidence"],
        "evidence_digest": sha256_bytes(canonical_json(result["evidence"])),
        "issued_at_shift": _current_shift(state),
        "issued_by": by,
    }
    payload["signature"] = sign_payload(_receipt_secret(state), payload)
    arch["receipts"][receipt_id] = payload
    order = _order(state, order_id)
    order.setdefault("credentials", []).append(receipt_id)
    _event(
        store,
        state,
        "archive_credential_issued",
        f"出具旧单 {order_id} 的承认凭证 {receipt_id}（证据摘要 {payload['evidence_digest'][:19]}…）。",
        order_id=order_id,
    )
    return payload


def verify_recognition_credential(state: Dict[str, Any], receipt: Dict[str, Any]) -> bool:
    from .security import verify_signature

    return verify_signature(_receipt_secret(state), receipt)


def query_receipt(
    store: Optional[Store], state: Dict[str, Any], receipt_id: str
) -> Dict[str, Any]:
    """重开一张凭证/回单，可查其结论与签名有效性。"""
    from .security import verify_signature

    arch = ensure_archive(state)
    receipt = arch["receipts"].get(receipt_id)
    if receipt is not None:
        return {
            "receipt_id": receipt_id,
            "kind": "recognition_credential",
            "order_id": receipt["order_id"],
            "verdict": receipt["verdict"],
            "issued_at_shift": receipt["issued_at_shift"],
            "issued_by": receipt["issued_by"],
            "signature_valid": verify_signature(_receipt_secret(state), receipt),
            "claimed_signer": receipt["evidence"].get("claimed_signer"),
            "signature_is_proof": False,
        }
    rr = arch["reading_room"]
    for red in rr["redemptions"]:
        if red["redemption_id"] == receipt_id:
            return {
                "receipt_id": receipt_id,
                "kind": "return_slip",
                "order_id": red["order_id"],
                "delivered_by": red["delivered_by"],
                "party": red["party"],
                "delegation_id": red["delegation_id"],
                "shift": red["shift"],
            }
    raise StateError(f"未知凭证/回单: {receipt_id}")


# --------------------------------------------------------------------------- #
# A、B 同组：两方案共同接得下的一张正单
# --------------------------------------------------------------------------- #
def immediate_cleanup_conflict(
    store: Optional[Store], state: Dict[str, Any], b_order_id: str
) -> Dict[str, Any]:
    """A 所约的"当天整体交还与清理"会毁掉同卷里 B 未登记的授权。

    返回 B 在该路径下为何无法核验——用于说明为何需要"见证 + 许可留档"。
    """
    arch = ensure_archive(state)
    b = _order(state, b_order_id)
    migrated = arch["services"]["witness"].get("migrated", [])
    if b["order_id"] in migrated:
        return {"resolvable": True, "reason": "B 已在见证日迁入名录"}
    if arch["volume"]["status"] == VOLUME_PURGED:
        return {
            "resolvable": False,
            "reason": "A 已即时清理同一完整档册；B 未事先登记，拆抄单页不能核出 B 的当年授权",
        }
    return {"resolvable": True, "reason": "原档仍完整，B 的授权尚可核验"}


def common_acceptance(
    store: Optional[Store],
    state: Dict[str, Any],
    order_id: str,
    *,
    witnessed: bool,
    retention_permitted: bool,
) -> Dict[str, Any]:
    """在"有人见证且许可留档"前提下，判定两方案共同接得下的一张正单。

    见证使 A 一类已登记的授权留在新名录；许可留档让完整原档保留到留存期限，
    于是 B 一类未事先登记、晚来的单也能凭完整原档核出当年授权。缺任一前提，
    同一张单就不能被两方案共同接下。
    """
    arch = ensure_archive(state)
    if not witnessed:
        raise StateError("没有见证人在场：晚来的单不能仅凭散页或口头迁移被承认")
    if not retention_permitted:
        raise StateError("未许可留档：即时清理后原档已毁，未登记的晚来单无从核验")
    if arch["volume"].get("status") != VOLUME_INTACT:
        raise StateError("完整原档已不在了，受控阅验也无从核出签发时人的权限")

    result = recognize(store, state, order_id)
    if result["verdict"] != ACCEPTED:
        raise StateError(
            f"该单结论为 {VERDICT_LABELS[result['verdict']]}，不是两方案可共同接下的正单"
        )
    order = _order(state, order_id)
    result["joint_basis"] = {
        "witnessed": True,
        "retention_permitted": True,
        "authorization_sources": result["evidence"]["authorization_sources"],
    }
    order["joint_accepted"] = True
    _event(
        store,
        state,
        "archive_common_acceptance",
        f"在见证且许可留档前提下，旧单 {order_id} 被两方案共同接为一张正单"
        f"（授权来源 {', '.join(result['evidence']['authorization_sources'])}）。",
        order_id=order_id,
    )
    return result


# --------------------------------------------------------------------------- #
# 只读汇总，便于报告
# --------------------------------------------------------------------------- #
def archive_summary(state: Dict[str, Any]) -> Dict[str, Any]:
    arch = ensure_archive(state)
    rr = arch["reading_room"]
    return {
        "volume": {
            "id": arch.get("volume_id"),
            "status": arch["volume"].get("status"),
            "contents": list(arch["volume"].get("contents", [])),
        },
        "maintainers": {
            k: {
                "name": v["name"],
                "hired_shift": v["hired_shift"],
                "retired_shift": v["retired_shift"],
                "scope": v.get("scope", {}),
            }
            for k, v in arch["maintainers"].items()
        },
        "orders": {
            k: {
                "verdict": v.get("legal_status"),
                "claimed_signer": v.get("claimed_signer"),
                "redeemed": v["delivery"].get("redeemed"),
                "delivered_by": v["delivery"].get("redeemed_by"),
            }
            for k, v in arch["orders"].items()
        },
        "services": {
            "selected": arch["services"].get("selected"),
            "witness_booked": arch["services"]["witness"].get("booked"),
            "migrated": list(arch["services"]["witness"].get("migrated", [])),
            "permanent_purge_promise": arch["services"].get("permanent_purge_promise"),
            "indefinite_retention_promise": arch["services"].get("indefinite_retention_promise"),
            "controlled_retention_until": arch["services"]["controlled"].get("retention_until_shift"),
        },
        "delegations": list(rr["delegations"].values()),
        "redemptions": list(rr["redemptions"]),
    }
