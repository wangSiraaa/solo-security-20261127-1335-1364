"""读档票出票、取件见证与断电接班状态机。

本模块在同一台窗口机器（沿用双槽更新控制器的 M1/M2/M3 与持久
JSON/JSONL 存储）之上，建模现场操作入口的读档业务：

- 现役槽、代次和开机回执决定当前实际打印路径；
- “纸是否已吐出/取走”与“是否允许再给一张可用票”是两个独立决定；
- 不记名实物票（bearer）取走时只留不含姓名的自持交付见证；
- 实名受托票（custodian）把实名受领凭据封存进独立受托柜，接班台
  只拿到查证结论，拿不到可按姓名反查的留档。

所有关键阶段都先落盘再模拟后续动作，因此进程在任意阶段后“断电”，
重新上电后都能按持久证据接续，而不是凭出票日志里未确认的愿望补票。
"""
from __future__ import annotations

import secrets
from typing import Any, Dict, List, Optional, Tuple

from .errors import PowerCut, StateError
from .security import sha256_bytes, sign_payload
from .store import Store, add_event, utc_now

TICKET_SCHEMA = "museum-read-archive-ticket/v1"
WITNESS_SCHEMA = "museum-pickup-witness/v1"
SEAL_SCHEMA = "museum-custodian-seal/v1"

# 两种接班设计（题面任选一种即可；本实现把两套都做成可运行策略，
# 每张订单在开立时固定其中一种，之后不可更改）。
BEARER = "bearer"          # 不记名、可转让；只留无姓名自持见证
CUSTODIAN = "custodian"    # 实名、权利人已许可受托留档

# 出票阶段（每个阶段转换后都原子落盘，断电可恢复）。
STAGES = (
    "requested",       # 读档请求已登记，尚未打印
    "printed",         # 打印机已吐出纸件，但取件事实未知
    "picked_up",       # 已确认取走/未取走，或见证确知为未知
    "handover_open",   # 下班换槽/断电，订单进入接班台待处理
    "stub_issued",     # 已出历史存根（不新增兑付权）
    "exchanged",       # 已换发新可用票，旧号兑付权转移
    "rejected",        # 证据不足，拒绝补件
)

# 取件事实。
PICKUP_CONFIRMED = "confirmed_taken"   # 有合法取件见证：纸确实被取走
PICKUP_UNKNOWN = "unknown"             # 见证确知为未知：不能认定原交
PICKUP_NOT_TAKEN = "not_taken"         # 纸件留窗，未被取走


class TicketError(StateError):
    """读档票业务规则被违反。"""


def _ticket_orders(state: Dict[str, Any]) -> Dict[str, Any]:
    return state.setdefault("read_archive_tickets", {})


def _cabinet(state: Dict[str, Any]) -> Dict[str, Any]:
    cabinet = state.setdefault(
        "custodian_cabinet",
        {"intakes": {}, "seals": {}},
    )
    cabinet.setdefault("intakes", {})
    cabinet.setdefault("seals", {})
    return cabinet


def _cabinet_secret(state: Dict[str, Any]) -> str:
    secret = state.get("custodian_cabinet_secret")
    if not secret:
        secret = secrets.token_hex(32)
        state["custodian_cabinet_secret"] = secret
    return secret


def _machine(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    try:
        return state["machines"][machine_id]
    except KeyError as exc:
        raise TicketError(f"未知机器号: {machine_id}") from exc


def _order(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    try:
        return _ticket_orders(state)[order_id]
    except KeyError as exc:
        raise TicketError(f"未知读档订单号: {order_id}") from exc


def _running_path(state: Dict[str, Any], machine_id: str) -> Dict[str, Any]:
    """返回当前真实打印路径：现役槽、代次、合同与最近开机结果。"""
    machine = _machine(state, machine_id)
    if machine.get("state") in ("disabled_repair_required", "retired_stopped"):
        raise TicketError(f"{machine_id} 已停用，现场操作入口不能接读档业务")
    last_boot = machine.get("last_boot") or {}
    if last_boot.get("result") in ("fail", "blocked"):
        raise TicketError(
            f"{machine_id} 最近开机结果为 {last_boot.get('result')}，现役打印路径不可信，拒绝出票"
        )
    slot = machine["active_slot"]
    slot_info = machine["slots"][slot]
    generation = int(slot_info["generation"])
    return {
        "machine": machine_id,
        "slot": slot,
        "generation": generation,
        "contract": "field-ops-v5" if generation == 5 else "field-ops-v6",
        "receipt_id": last_boot.get("receipt_id"),
    }


def _new_id(state: Dict[str, Any], key: str, prefix: str) -> str:
    seq = int(state.get(key, 1))
    state[key] = seq + 1
    return f"{prefix}{seq:05d}"


def _paper_secret() -> str:
    """纸号本身的持有者秘密：见证只承诺它的摘要，不印姓名。"""
    return secrets.token_hex(16)


def _witness_secret() -> str:
    return secrets.token_hex(16)


# ---------------------------------------------------------------------------
# 开立与打印
# ---------------------------------------------------------------------------

def open_ticket_order(
    store: Store,
    state: Dict[str, Any],
    machine_id: str,
    *,
    archive_ref: str,
    policy: str,
    content_digest: str,
    holder: Optional[str] = None,
    custodian_consent: bool = False,
    order_id: Optional[str] = None,
    power_loss_after: Optional[str] = None,
) -> Dict[str, Any]:
    """从真实安装/开机/打印路径接入一张新读档票。

    policy=bearer 时不接受任何姓名留档；policy=custodian 时必须有
    权利人和受托留档许可，且实名凭据立即封存，接班台只见结论。
    """
    if policy not in (BEARER, CUSTODIAN):
        raise TicketError(f"未知接班设计: {policy}")
    if not archive_ref or not content_digest:
        raise TicketError("读档单必须给出材料号 archive_ref 与内容摘要 content_digest")
    path = _running_path(state, machine_id)

    order_id = order_id or _new_id(state, "next_ticket_order_seq", "RA-")
    if order_id in _ticket_orders(state):
        raise TicketError(f"读档订单号已存在: {order_id}")

    if policy == CUSTODIAN:
        if not holder:
            raise TicketError("实名受托票必须登记权利人姓名")
        if not custodian_consent:
            raise TicketError(
                "实名材料存根只能给已同意由核验人留存查证关系的权利人；缺少受托许可"
            )
    elif holder:
        raise TicketError(
            "不记名可转让票不得把顾客姓名留在出票记录里，事后不能按实名反查"
        )

    record: Dict[str, Any] = {
        "schema": TICKET_SCHEMA,
        "order_id": order_id,
        "machine": machine_id,
        "archive_ref": archive_ref,
        "content_digest": content_digest,
        "policy": policy,
        "stage": "requested",
        "created_shift": int(state["clock"]["shift"]),
        "created_path": path,
        "printed_path": None,
        "ticket": None,
        "pickup": None,
        "redeem_state": "unredeemed",      # unredeemed/redeemed/cancelled
        "redeem_events": [],
        "exchanged_from": None,
        "exchanged_to": None,
        "stubs": [],
        "decisions": [],
        "power_loss_after": power_loss_after,
    }
    _ticket_orders(state)[order_id] = record

    if policy == CUSTODIAN:
        # 实名信息只进独立受托柜；订单记录里自始至终没有姓名。
        # 柜密钥在首次封存前就固化进持久状态，重开后签名仍可验。
        cabinet_secret = _cabinet_secret(state)
        intake = {
            "schema": "museum-custodian-intake/v1",
            "order_id": order_id,
            "holder": holder,
            "holder_consent": True,
            "scope": "pickup-verification-and-history-stub",
            "at": utc_now(),
        }
        intake["seal_signature"] = sign_payload(cabinet_secret, intake)
        _cabinet(state)["intakes"][order_id] = intake

    add_event(
        store,
        state,
        "ticket_opened",
        f"读档单 {order_id} 已在 {machine_id} {path['slot']} 槽第{path['generation']}代现场入口登记（{policy}）。",
        machine_id=machine_id,
        order_id=order_id,
        policy=policy,
    )
    store.save(state)
    if power_loss_after == "requested":
        raise PowerCut("requested")
    return record


def print_ticket(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    power_loss_after: Optional[str] = None,
) -> Dict[str, Any]:
    """现役槽打印纸票。打印成功只说明纸上有编号，不说明已被取走。"""
    record = _order(state, order_id)
    if record["stage"] != "requested":
        raise TicketError(f"订单 {order_id} 阶段为 {record['stage']}，不能重复打印原票")
    path = _running_path(state, record["machine"])
    ticket_no = _new_id(state, "next_ticket_no_seq", "T-")
    paper_secret = _paper_secret()
    ticket = {
        "ticket_no": ticket_no,
        "order_id": order_id,
        "machine": record["machine"],
        "slot": path["slot"],
        "generation": path["generation"],
        "archive_ref": record["archive_ref"],
        # 公开内容以摘要表示；相同内容的另一件不会因此等同本纸。
        "content_digest": record["content_digest"],
        "paper_secret_hash": sha256_bytes(paper_secret.encode("utf-8")),
        "paper_secret": paper_secret,  # 仅随实物交付的核验秘密，不按姓名建索引
        "printed_at": utc_now(),
        "printed_shift": int(state["clock"]["shift"]),
        "print_confirm": False,        # 出票日志尚未等到确认
        "valid": True,
    }
    record["ticket"] = ticket
    record["printed_path"] = path
    record["stage"] = "printed"
    add_event(
        store,
        state,
        "ticket_printed",
        f"{ticket_no} 已由 {path['slot']} 槽第{path['generation']}代打印吐出；打印确认缺失，取件事实未定。",
        machine_id=record["machine"],
        order_id=order_id,
        ticket_no=ticket_no,
        slot=path["slot"],
        generation=path["generation"],
    )
    store.save(state)
    if power_loss_after == "printed":
        raise PowerCut("printed")
    return ticket


# ---------------------------------------------------------------------------
# 取件见证（设计一：不记名自持见证；设计二：受托柜封存）
# ---------------------------------------------------------------------------

def _device_secret(state: Dict[str, Any], machine_id: str) -> str:
    return _machine(state, machine_id)["device_secret"]


def verify_device_witness(state: Dict[str, Any], witness: Dict[str, Any]) -> bool:
    """核验设备对交付见证的签名（签名字段名是 device_signature）。"""
    body = {k: v for k, v in witness.items() if k != "device_signature"}
    expected = sign_payload(_device_secret(state, witness["machine"]), body)
    actual = witness.get("device_signature")
    return bool(actual) and actual == expected


def verify_cabinet_seal(state: Dict[str, Any], seal: Dict[str, Any]) -> bool:
    """核验受托柜对实名封的签名（签名字段名是 seal_signature）。"""
    body = {k: v for k, v in seal.items() if k != "seal_signature"}
    expected = sign_payload(state.get("custodian_cabinet_secret", ""), body)
    actual = seal.get("seal_signature")
    return bool(actual) and actual == expected


def record_pickup(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    taken: bool,
    witness_known: bool = True,
    by: str = "window-staff",
) -> Tuple[Dict[str, Any], Optional[str]]:
    """登记取件事实并留下对应证据，返回 (持久取件记录, 自持见证秘密)。

    witness_known=False 用于题面“固定持卡人只改当次取件从见证确知为
    未知”：纸可能已被游客取走，但现场没有可验证见证，系统必须把原交
    认定改为 unknown，而不是当成已交或未交。bearer 票的自持秘密只在
    返回值里出现一次，持久状态只存摘要。
    """
    record = _order(state, order_id)
    if record["stage"] != "printed" and not (
        record["stage"] == "exchanged" and record.get("ticket")
    ):
        raise TicketError(f"订单 {order_id} 不在可登记取件阶段: {record['stage']}")
    # 换发后的新纸再次取件时，保留 exchanged 阶段，只刷新取件证据。
    preserve_stage = record["stage"] if record["stage"] == "exchanged" else None
    machine_id = record["machine"]
    ticket = record["ticket"]

    if not witness_known:
        pickup = {
            "fact": PICKUP_UNKNOWN,
            "witness": None,
            "recorded_by": by,
            "at": utc_now(),
            "shift": int(state["clock"]["shift"]),
            "note": "取件见证确知为未知：不能认定原交，也不能否认纸曾吐出",
        }
        record["pickup"] = pickup
        record["stage"] = preserve_stage or "picked_up"
        add_event(
            store,
            state,
            "pickup_unknown",
            f"{ticket['ticket_no']} 取件见证为未知；原交认定随之改为 unknown。",
            machine_id=machine_id,
            order_id=order_id,
            ticket_no=ticket["ticket_no"],
        )
        store.save(state)
        return pickup, None

    fact = PICKUP_CONFIRMED if taken else PICKUP_NOT_TAKEN
    transient: Optional[str]
    if record["policy"] == BEARER:
        # 设计一：每张实物纸取走时取得自身可验证、不依赖留姓名的交付见证。
        witness, transient = _bearer_witness(state, record, taken=taken)
    else:
        # 设计二：实名受领凭据封存进独立受托柜；本订单只保存查证结论。
        witness, transient = _custodian_seal(store, state, record, taken=taken, by=by)

    pickup = {
        "fact": fact,
        "witness": witness,
        "recorded_by": by,
        "at": utc_now(),
        "shift": int(state["clock"]["shift"]),
    }
    record["pickup"] = pickup
    record["stage"] = preserve_stage or "picked_up"
    add_event(
        store,
        state,
        "pickup_recorded",
        f"{ticket['ticket_no']} 取件事实={fact}，证据类型={witness['kind']}。",
        machine_id=machine_id,
        order_id=order_id,
        ticket_no=ticket["ticket_no"],
        fact=fact,
        witness_kind=witness["kind"],
    )
    store.save(state)
    return pickup, transient


def _bearer_witness(
    state: Dict[str, Any], record: Dict[str, Any], *, taken: bool
) -> Tuple[Dict[str, Any], str]:
    """无姓名交付见证：只承诺纸号摘要、纸秘摘要和取件事实。"""
    ticket = record["ticket"]
    witness_secret = _witness_secret()
    body: Dict[str, Any] = {
        "schema": WITNESS_SCHEMA,
        "kind": "bearer_self_witness",
        "witness_id": _new_id(state, "next_witness_seq", "W-"),
        "order_id": record["order_id"],
        "ticket_no": ticket["ticket_no"],
        "ticket_paper_hash": ticket["paper_secret_hash"],
        "machine": record["machine"],
        "slot": ticket["slot"],
        "generation": ticket["generation"],
        "fact": PICKUP_CONFIRMED if taken else PICKUP_NOT_TAKEN,
        "shift": int(state["clock"]["shift"]),
        "at": utc_now(),
        # 刻意不含 holder/姓名；任何人不能凭此按实名反查。
        "named_subject": None,
        "witness_secret_hash": sha256_bytes(witness_secret.encode("utf-8")),
    }
    body["device_signature"] = sign_payload(_device_secret(state, record["machine"]), body)
    return body, witness_secret


def _custodian_seal(
    store: Store, state: Dict[str, Any], record: Dict[str, Any], *, taken: bool, by: str
) -> Tuple[Dict[str, Any], None]:
    """实名凭据封存：受托柜保存实名封，订单侧只保存封号和结论。"""
    intake = _cabinet(state)["intakes"].get(record["order_id"])
    # 封存的是“当时取件”这一历史事实：开立时权利人已许可留档即可建封。
    # 当前受托范围是否仍许可，由后续查证/出内容环节独立判断。
    if not intake:
        raise TicketError("受托柜缺少该订单的实名受托登记，不能封存受领凭据")
    ticket = record["ticket"]
    seal_id = _new_id(state, "next_seal_seq", "S-")
    seal_body = {
        "schema": SEAL_SCHEMA,
        "seal_id": seal_id,
        "order_id": record["order_id"],
        "ticket_no": ticket["ticket_no"],
        "holder": intake["holder"],
        "holder_consent": True,
        "fact": PICKUP_CONFIRMED if taken else PICKUP_NOT_TAKEN,
        "machine": record["machine"],
        "shift": int(state["clock"]["shift"]),
        "at": utc_now(),
    }
    seal_body["seal_signature"] = sign_payload(_cabinet_secret(state), seal_body)
    _cabinet(state)["seals"][seal_id] = seal_body

    # 订单侧只留查证结论（封号 + 事实 + 柜签名），不留姓名。
    conclusion = {
        "kind": "custodian_seal_ref",
        "seal_id": seal_id,
        "order_id": record["order_id"],
        "ticket_no": ticket["ticket_no"],
        "fact": seal_body["fact"],
        "seal_signature": seal_body["seal_signature"],
        "named_subject_in_cabinet": True,
    }
    add_event(
        store,
        state,
        "custodian_sealed",
        f"实名受领凭据已封存进受托柜 {seal_id}；订单侧仅保留查证结论，接班台看不到姓名。",
        machine_id=record["machine"],
        order_id=record["order_id"],
        seal_id=seal_id,
    )
    return conclusion, None


# ---------------------------------------------------------------------------
# 取件证据事后修正：见证未知 <-> 见证恢复；受托范围变化
# ---------------------------------------------------------------------------

def amend_pickup_evidence(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    witness_known: bool,
    taken: Optional[bool] = None,
    by: str = "window-staff",
) -> Tuple[Dict[str, Any], Optional[str]]:
    """固定持卡人、只改当次取件见证：原交认定必须随之改变。

    从“确知未知”恢复为有据见证时，按当前策略重新生成证据；
    反过来把见证改为未知时，清除原交认定（历史事件仍在日志里）。
    返回 (取件记录, 自持见证秘密)，与 record_pickup 对齐。
    """
    record = _order(state, order_id)
    if record["stage"] not in ("picked_up", "handover_open", "stub_issued"):
        raise TicketError(f"订单 {order_id} 尚无取件证据可修正: {record['stage']}")

    if not witness_known:
        pickup = {
            "fact": PICKUP_UNKNOWN,
            "witness": None,
            "recorded_by": by,
            "at": utc_now(),
            "shift": int(state["clock"]["shift"]),
            "note": "见证被改回未知：原交认定同步变为 unknown",
        }
        record["pickup"] = pickup
        add_event(
            store,
            state,
            "pickup_evidence_to_unknown",
            f"{order_id} 取件见证改为未知，原交认定不再成立。",
            machine_id=record["machine"],
            order_id=order_id,
        )
        store.save(state)
        return pickup, None

    if taken is None:
        raise TicketError("恢复取件证据必须明确 taken=True/False")
    # 重新走一遍证据生成；stage 临时回到 printed 以复用 record_pickup。
    previous_stage = record["stage"]
    record["stage"] = "printed"
    pickup, transient = record_pickup(
        store, state, order_id, taken=taken, witness_known=True, by=by
    )
    record["stage"] = previous_stage
    add_event(
        store,
        state,
        "pickup_evidence_restored",
        f"{order_id} 取件证据已恢复，原交认定={pickup['fact']}。",
        machine_id=record["machine"],
        order_id=order_id,
        fact=pickup["fact"],
    )
    store.save(state)
    return pickup, transient


def amend_custodian_scope(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    consent: bool,
    by: str = "verifier",
) -> Dict[str, Any]:
    """只改来办者的受托留档范围（许可收回/重新授予）。"""
    record = _order(state, order_id)
    if record["policy"] != CUSTODIAN:
        raise TicketError("受托范围只存在于实名受托票")
    intake = _cabinet(state)["intakes"].get(order_id)
    if not intake:
        raise TicketError("受托柜没有该订单的实名登记")
    intake["holder_consent"] = bool(consent)
    intake["scope_updated_by"] = by
    intake["scope_updated_at"] = utc_now()
    intake["seal_signature"] = sign_payload(_cabinet_secret(state), intake)
    add_event(
        store,
        state,
        "custodian_scope_changed",
        f"{order_id} 受托留档许可改为 {consent}；窗口出件资格随之变化。",
        machine_id=record["machine"],
        order_id=order_id,
        consent=consent,
    )
    store.save(state)
    return {"order_id": order_id, "holder_consent": intake["holder_consent"]}


def window_content_release(state: Dict[str, Any], order_id: str, claim: Dict[str, Any]) -> Dict[str, Any]:
    """窗口是否可以向来办者出具打印内容（区别于出存根/换票）。"""
    record = _order(state, order_id)
    if record["policy"] == BEARER:
        # 不记名票：只认实物纸秘；任何他人即使熟悉内容也拿不到再打印。
        ticket = record.get("ticket") or {}
        secret = claim.get("paper_secret")
        ok = bool(
            secret
            and ticket.get("paper_secret_hash") == sha256_bytes(str(secret).encode("utf-8"))
        )
        return {
            "order_id": order_id,
            "release_printed_content": ok,
            "reason": "bearer paper secret matched" if ok else "不记名票缺少实物纸秘，窗口不得再出打印内容",
        }
    # 受托票：受托范围不再许可时，窗口不得向他出打印内容。
    intake = _cabinet(state)["intakes"].get(order_id)
    ok = bool(intake and intake.get("holder_consent") and claim.get("kind") == "custodian_holder"
              and verify_custodian_claim(state, order_id, claim.get("holder", "")))
    return {
        "order_id": order_id,
        "release_printed_content": ok,
        "reason": "受托查证通过且许可有效" if ok else "受托范围未许可或查证未过，窗口不得出打印内容",
    }


# ---------------------------------------------------------------------------
# 下班换槽 / 断电接班
# ---------------------------------------------------------------------------

def close_shift_for_handover(
    store: Store, state: Dict[str, Any], machine_id: str
) -> List[Dict[str, Any]]:
    """下班换槽：把本机所有未结清读档单转为接班台可查的接手材料。"""
    handover: List[Dict[str, Any]] = []
    for record in _ticket_orders(state).values():
        if record["machine"] != machine_id:
            continue
        if record["stage"] in ("handover_open", "stub_issued", "exchanged", "rejected"):
            continue
        record["stage"] = "handover_open"
        material = handover_material(state, record["order_id"])
        handover.append(material)
        add_event(
            store,
            state,
            "handover_opened",
            f"下班换槽：{record['order_id']} 转入接班台，原设备={record['machine']} "
            f"出票槽={record['ticket']['slot'] if record['ticket'] else '-'} "
            f"取件事实={record['pickup']['fact'] if record['pickup'] else '无见证'}。",
            machine_id=machine_id,
            order_id=record["order_id"],
        )
    store.save(state)
    return handover


def handover_material(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """从原设备、出票时现役槽与取件事实生成可查询的接手材料（不含姓名）。"""
    record = _order(state, order_id)
    ticket = record.get("ticket") or {}
    pickup = record.get("pickup")
    return {
        "order_id": order_id,
        "policy": record["policy"],
        "origin_machine": record["machine"],
        "created_path": record["created_path"],
        "printed_path": record["printed_path"],
        "ticket_no": ticket.get("ticket_no"),
        "ticket_valid": ticket.get("valid"),
        "redeem_state": record["redeem_state"],
        "pickup_fact": pickup["fact"] if pickup else "no_witness",
        "witness_kind": (pickup["witness"] or {}).get("kind") if pickup else None,
        "stage": record["stage"],
        "exchanged_to": record.get("exchanged_to"),
        "stub_count": len(record.get("stubs", [])),
    }


def resume_ticket_pending(store: Store, state: Dict[str, Any]) -> List[str]:
    """重新上电：把未结清单据按持久证据接到接班台。

    掉电时打印确认可能永远不会来；恢复只承认持久的取件见证，
    未确认的出票日志不会被当成“纸没取走”。若换号在旧号作废后
    中断，则登记 exchange_interrupted，等下次换号调用续做。
    """
    resumed: List[str] = []
    for record in _ticket_orders(state).values():
        ticket = record.get("ticket")
        if ticket and not ticket.get("valid") and record.get("exchanged_to") is None and \
                record["stage"] not in ("rejected", "exchanged"):
            record["exchange_interrupted"] = True
            record["stage"] = "handover_open"
            resumed.append(record["order_id"])
            add_event(
                store,
                state,
                "exchange_resume_pending",
                f"重新上电：{record['order_id']} 旧号已作废但新号未生成，换号需续做；不会补第二张票。",
                machine_id=record["machine"],
                order_id=record["order_id"],
            )
            continue
        if record["stage"] in ("requested", "printed", "picked_up"):
            record["stage"] = "handover_open"
            resumed.append(record["order_id"])
            add_event(
                store,
                state,
                "ticket_resume",
                f"重新上电：{record['order_id']} 按持久证据转入接班台；"
                "未等到确认的出票日志不构成取件或未取件结论。",
                machine_id=record["machine"],
                order_id=record["order_id"],
            )
    store.save(state)
    return resumed


# ---------------------------------------------------------------------------
# 核销消息（迟到、重放都不能改写历史）
# ---------------------------------------------------------------------------

def receive_redeem_message(
    store: Store,
    state: Dict[str, Any],
    ticket_no: str,
    *,
    result: str,
    source_window: str,
) -> Dict[str, Any]:
    """接收核销/取消消息。消息只追加，不改写先前到底交过哪张纸。"""
    if result not in ("redeemed", "cancelled"):
        raise TicketError("核销消息 result 只能是 redeemed 或 cancelled")
    record = _find_by_ticket(state, ticket_no)
    event = {
        "ticket_no": ticket_no,
        "result": result,
        "source_window": source_window,
        "at": utc_now(),
        "shift": int(state["clock"]["shift"]),
    }
    record["redeem_events"].append(event)
    # 同一消息重放幂等：已 redeemed/cancelled 不因迟到消息回退或翻转。
    if record["redeem_state"] == "unredeemed":
        record["redeem_state"] = result
    add_event(
        store,
        state,
        "redeem_message",
        f"收到 {ticket_no} 的{result}消息（来源 {source_window}）；历史交付认定不变。",
        machine_id=record["machine"],
        order_id=record["order_id"],
        ticket_no=ticket_no,
        result=result,
    )
    store.save(state)
    return event


def _find_by_ticket(state: Dict[str, Any], ticket_no: str) -> Dict[str, Any]:
    for record in _ticket_orders(state).values():
        ticket = record.get("ticket")
        if ticket and ticket.get("ticket_no") == ticket_no:
            return record
    raise TicketError(f"未知纸号: {ticket_no}")


# ---------------------------------------------------------------------------
# 接班台决定：存根 / 有条件换号 / 拒绝
# ---------------------------------------------------------------------------

def verify_bearer_witness(state: Dict[str, Any], order_id: str, witness_secret: str) -> bool:
    """核验自持交付见证：只比对见证秘密摘要，不查姓名。"""
    record = _order(state, order_id)
    pickup = record.get("pickup")
    if not pickup or not pickup.get("witness"):
        return False
    witness = pickup["witness"]
    if witness.get("kind") != "bearer_self_witness":
        return False
    return witness.get("witness_secret_hash") == sha256_bytes(witness_secret.encode("utf-8"))


def verify_custodian_claim(state: Dict[str, Any], order_id: str, holder: str) -> bool:
    """接班台向受托柜查证：只拿回布尔结论，姓名不离开受托柜。"""
    record = _order(state, order_id)
    if record["policy"] != CUSTODIAN:
        return False
    pickup = record.get("pickup")
    if not pickup or not pickup.get("witness"):
        return False
    seal_id = pickup["witness"].get("seal_id")
    seal = _cabinet(state)["seals"].get(seal_id or "")
    intake = _cabinet(state)["intakes"].get(order_id)
    if not seal or not intake:
        return False
    if not intake.get("holder_consent"):
        return False
    cabinet_secret = state.get("custodian_cabinet_secret", "")
    if not verify_cabinet_seal(state, seal):
        return False
    # 查证在受托柜内完成，外部只得到结论。
    return seal["holder"] == holder and intake["holder"] == holder


def _evaluate_claim(
    state: Dict[str, Any],
    record: Dict[str, Any],
    claim: Dict[str, Any],
    *,
    for_exchange: bool = False,
) -> Dict[str, Any]:
    """接班台凭核销记录、实物和持卡人资格作出的统一判定。"""
    kind = claim.get("kind")
    base: Dict[str, Any] = {
        "order_id": record["order_id"],
        "for_exchange": for_exchange,
        "claim_kind": kind,
        "at": utc_now(),
    }

    # 任何只凭纸号后几位、相同文字、空口声明的申请一律不构成持有者身份。
    if kind in ("content_only", "suffix_only", "verbal"):
        return {
            **base,
            "accepted": False,
            "reason": "纸号后几位、相同公开文字及空口声明不构成持有者身份",
        }

    if record["policy"] == BEARER:
        if kind != "bearer_paper":
            return {**base, "accepted": False, "reason": "不记名票只能凭实物纸与自持见证办理，不接受实名/受托主张"}
        ticket = record.get("ticket") or {}
        paper_secret = claim.get("paper_secret")
        if paper_secret is None:
            return {**base, "accepted": False, "reason": "未出示实物纸秘，不能认定为原纸持有者"}
        if ticket.get("paper_secret_hash") != sha256_bytes(
            str(paper_secret).encode("utf-8")
        ):
            return {**base, "accepted": False, "reason": "实物纸秘不符，不能认定为原纸持有者"}
        witness_ok = False
        pickup = record.get("pickup")
        if pickup and pickup.get("witness") and pickup["witness"].get("kind") == "bearer_self_witness":
            witness_ok = verify_bearer_witness(state, record["order_id"], claim.get("witness_secret", ""))
        if not witness_ok:
            return {**base, "accepted": False, "reason": "缺少自持交付见证，遗失后不能凭熟悉内容的人申请恢复"}
        if for_exchange and record["redeem_state"] in ("redeemed", "cancelled"):
            return {
                **base,
                "accepted": False,
                "reason": f"旧号已 {record['redeem_state']}，只持原纸不能让两张有效票同时存在",
            }
        return {
            **base,
            "accepted": True,
            "basis": "bearer_paper_plus_self_witness" + ("; old number still live" if for_exchange else "; history stub only"),
        }

    if record["policy"] == CUSTODIAN:
        if kind != "custodian_holder":
            return {**base, "accepted": False, "reason": "受托票只接受权利人本人经受托柜查证的主张"}
        if not verify_custodian_claim(state, record["order_id"], claim.get("holder", "")):
            return {**base, "accepted": False, "reason": "受托柜查证未通过：或许可范围不含本次留档"}
        if for_exchange and record["redeem_state"] in ("redeemed", "cancelled"):
            return {
                **base,
                "accepted": False,
                "reason": "旧号已核销/取消；受托凭据只能补历史存根，不能再发可兑付新票",
            }
        return {
            **base,
            "accepted": True,
            "basis": "custodian cabinet positive; redemption desk confirmed",
        }

    return {**base, "accepted": False, "reason": f"未知策略 {record['policy']}"}


def issue_history_stub(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    claim: Dict[str, Any],
    by: str = "handover-desk",
) -> Dict[str, Any]:
    """出历史存根：证明曾经发生过什么，绝不新增兑付权。

    claim 形态：
      {"kind": "bearer_paper", "paper_secret": ..., "witness_secret": ...}
      {"kind": "custodian_holder", "holder": ...}
      {"kind": "content_only", ...}   # 只知道公开内容/纸号后几位，必拒
    """
    record = _order(state, order_id)
    decision = _evaluate_claim(state, record, claim)
    if not decision["accepted"]:
        record["decisions"].append(decision)
        add_event(
            store,
            state,
            "stub_rejected",
            f"{order_id} 历史存根申请被拒：{decision['reason']}",
            machine_id=record["machine"],
            order_id=order_id,
        )
        store.save(state)
        raise TicketError(decision["reason"])

    stub_no = _new_id(state, "next_stub_seq", "H-")
    stub = {
        "stub_no": stub_no,
        "order_id": order_id,
        "ticket_no": (record.get("ticket") or {}).get("ticket_no"),
        "kind": "history_stub",
        "grants_redemption": False,          # 存根永远不会变成第二张可用票
        "pickup_fact": record["pickup"]["fact"] if record.get("pickup") else "no_witness",
        "redeem_state": record["redeem_state"],
        "basis": decision["basis"],
        "issued_by": by,
        "at": utc_now(),
    }
    record["stubs"].append(stub)
    if record["stage"] == "handover_open":
        record["stage"] = "stub_issued"
    add_event(
        store,
        state,
        "history_stub_issued",
        f"{order_id} 出具历史存根 {stub_no}（不新增兑付权），依据={decision['basis']}。",
        machine_id=record["machine"],
        order_id=order_id,
        stub_no=stub_no,
    )
    store.save(state)
    return stub


def exchange_ticket(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    *,
    claim: Dict[str, Any],
    by: str = "handover-desk",
    power_loss_after: Optional[str] = None,
) -> Dict[str, Any]:
    """有条件换号：旧号兑付权转移到新号，保证两张有效票永不并存。"""
    record = _order(state, order_id)
    old_ticket = record.get("ticket")
    interrupted = bool(record.pop("exchange_interrupted", False))

    if not interrupted:
        decision = _evaluate_claim(state, record, claim, for_exchange=True)
        if not decision["accepted"]:
            record["decisions"].append(decision)
            add_event(
                store,
                state,
                "exchange_rejected",
                f"{order_id} 换号申请被拒：{decision['reason']}",
                machine_id=record["machine"],
                order_id=order_id,
            )
            store.save(state)
            raise TicketError(decision["reason"])

        # 先作废旧号并落盘，再生成新号——任何时刻都不会有两张有效票。
        if old_ticket:
            old_ticket["valid"] = False
        add_event(
            store,
            state,
            "old_ticket_voided",
            f"{old_ticket['ticket_no'] if old_ticket else order_id} 已在换号前作废；旧核销状态={record['redeem_state']}。",
            machine_id=record["machine"],
            order_id=order_id,
        )
        store.save(state)
        if power_loss_after == "voided":
            raise PowerCut("voided")
    else:
        add_event(
            store,
            state,
            "exchange_resumed",
            f"{order_id} 续做断电前已落盘的换号：旧号 {old_ticket['ticket_no'] if old_ticket else '-'} 早已作废。",
            machine_id=record["machine"],
            order_id=order_id,
        )

    old_redeem = record["redeem_state"]
    path = _running_path(state, record["machine"])
    new_no = _new_id(state, "next_ticket_no_seq", "T-")
    paper_secret = _paper_secret()
    new_ticket = {
        "ticket_no": new_no,
        "order_id": order_id,
        "machine": record["machine"],
        "slot": path["slot"],
        "generation": path["generation"],
        "archive_ref": record["archive_ref"],
        "content_digest": record["content_digest"],
        "paper_secret_hash": sha256_bytes(paper_secret.encode("utf-8")),
        "paper_secret": paper_secret,
        "printed_at": utc_now(),
        "printed_shift": int(state["clock"]["shift"]),
        "print_confirm": True,
        "valid": True,
        "replaces": old_ticket["ticket_no"] if old_ticket else None,
    }
    record["exchanged_from"] = old_ticket["ticket_no"] if old_ticket else None
    record["exchanged_to"] = new_no
    record["ticket"] = new_ticket
    # 新号继承旧号的核销状态：已核销的不会因换号复活成可兑付票。
    record["redeem_state"] = old_redeem
    record["stage"] = "exchanged"
    add_event(
        store,
        state,
        "ticket_exchanged",
        f"{order_id} 换发 {new_no}，旧号 {new_ticket['replaces']} 已作废；两张有效票未并存。",
        machine_id=record["machine"],
        order_id=order_id,
        new_ticket_no=new_no,
        old_ticket_no=new_ticket['replaces'],
    )
    store.save(state)
    return new_ticket


# ---------------------------------------------------------------------------
# 查询
# ---------------------------------------------------------------------------

def query_order(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    """凭一条订单号辨别原交、当前核销状态和实际换出的新号。"""
    record = _order(state, order_id)
    ticket = record.get("ticket") or {}
    pickup = record.get("pickup")
    return {
        "order_id": order_id,
        "policy": record["policy"],
        "stage": record["stage"],
        "origin_machine": record["machine"],
        "printed_slot": (record.get("printed_path") or {}).get("slot"),
        "printed_generation": (record.get("printed_path") or {}).get("generation"),
        "current_ticket_no": ticket.get("ticket_no"),
        "current_ticket_valid": ticket.get("valid"),
        "exchanged_from": record.get("exchanged_from"),
        "exchanged_to": record.get("exchanged_to"),
        "original_delivery_fact": pickup["fact"] if pickup else "no_witness",
        "redeem_state": record["redeem_state"],
        "redeem_event_count": len(record.get("redeem_events", [])),
        "stubs": [s["stub_no"] for s in record.get("stubs", [])],
        "exchange_interrupted": bool(record.get("exchange_interrupted")),
        "holder_name_visible": False,  # 任何查询入口都不回显姓名
    }


def holder_outlook(state: Dict[str, Any], order_id: str, claim: Dict[str, Any]) -> Dict[str, Any]:
    """持卡者凭单号查：已交存根 / 有效换票 / 仍须等待的一项原因。"""
    record = _order(state, order_id)
    decision = _evaluate_claim(state, record, claim)
    ticket = record.get("ticket") or {}
    if not decision["accepted"]:
        return {
            "order_id": order_id,
            "outlook": "must_wait",
            "reason": decision["reason"],
            "available_now": [],
        }
    available: List[str] = []
    if record.get("stubs"):
        available.append("history_stub:" + record["stubs"][-1]["stub_no"])
    if ticket.get("valid") and record["redeem_state"] == "unredeemed":
        available.append("valid_ticket:" + ticket["ticket_no"])
    if not available:
        return {
            "order_id": order_id,
            "outlook": "must_wait",
            "reason": "证据可受理，但当前无可直接领取的件；需接班台实际办理所选业务",
            "available_now": [],
        }
    return {"order_id": order_id, "outlook": "ready", "available_now": available}
