"""现场业务数据状态机：服务合同、订单签回、权威介质交接与掉电。

与程序槽状态机（:mod:`museum_update.controller`）分开记账，但会读取它的
真实活动槽来判断"当前实际运行第几代程序"，绝不凭程序代号推定历史承诺。

两条店方在客户下单前必须选定的服务路线：

- ``ROLLBACK_SAFE``（卖保回退合同）：旧机保留能独立理解的五代权威资料，
  交接期照常承接两代共同的公开业务；遇到五代无法无损表达的馆内阅览，
  必须**明确未承接**（落一笔带原因的拒办留痕，而不是默默收下）。
- ``NEW_LEDGER``（转新制账簿）：接受并兑现馆内阅览；一旦产生这种权利，
  未经正式转出处理的旧台拿不到自称等效的五代副本。
"""
from __future__ import annotations

import json
import os
import secrets
from typing import Any, Dict, List, Optional

from . import catalog as cat
from .errors import BusinessError, PowerCut
from .media import AuthorityLedger, Medium
from .security import sha256_bytes, sign_payload
from .store import Store, utc_now

# 服务合同。
ROLLBACK_SAFE = "ROLLBACK_SAFE"
NEW_LEDGER = "NEW_LEDGER"
CONTRACTS = frozenset({ROLLBACK_SAFE, NEW_LEDGER})

# 权威介质标识。
MEDIUM_V5 = "medium-v5-compatible"
MEDIUM_V6 = "medium-v6-new-ledger"

# 订单与留痕状态。
FULFILLED = "FULFILLED"
DECLINED = "DECLINED"
TRIAL_DISPLAY = "TRIAL_DISPLAY"

# 权威交接（转账）阶段。
PHASE_IDLE = "idle"
PHASE_PREPARED = "prepared"
PHASE_G6_WRITTEN = "g6_written"
PHASE_V5_FROZEN = "v5_frozen"
PHASE_COMMITTED = "committed"


class BusinessStore:
    """现场业务状态，独立于程序槽状态落盘。"""

    def __init__(self, store: Store) -> None:
        self.store = store
        self.path = store.root / "business-state.json"
        self.authority = AuthorityLedger(store)

    def exists(self) -> bool:
        return self.path.is_file()

    def load(self) -> Dict[str, Any]:
        if not self.path.is_file():
            raise FileNotFoundError(
                f"现场业务状态尚未初始化: {self.path}；请先运行 catalog-init"
            )
        return json.loads(self.path.read_text(encoding="utf-8"))

    def save(self, state: Dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        state["saved_at"] = utc_now()
        tmp = self.path.with_name(self.path.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(state, fh, ensure_ascii=False, indent=2, sort_keys=True)
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)
        Store._fsync_directory(self.path.parent)


def _bevent(store: Store, state: Dict[str, Any], kind: str, message: str, **details: Any) -> None:
    """业务事件：序号在业务状态里独立维护，同时追加进同一本 JSONL。"""
    seq = int(state.setdefault("next_event_seq", 1))
    state["next_event_seq"] = seq + 1
    event = {
        "seq": seq,
        "at": utc_now(),
        "domain": "business",
        "kind": kind,
        "machine": details.pop("machine_id", None),
        "message": message,
        "details": details,
    }
    state.setdefault("events", []).append(event)
    store.append_journal(event)


def _v5_partition(
    entries: List[cat.CatalogEntry],
) -> tuple[List[cat.CatalogEntry], List[str]]:
    """区分五代可无损表达的条目与必须密封的条目；后者绝不改写成公开。"""
    compatible = [e for e in entries if e.access in cat.GEN5_STATES]
    excluded = [e.catalog_id for e in entries if e.access not in cat.GEN5_STATES]
    return compatible, excluded


def _write_v5_compatible(
    store: Store, entries: List[cat.CatalogEntry]
) -> tuple[str, List[str]]:
    """写五代兼容簿：可表达条目正常写，馆内条目以密封哨兵保留（不可读）。"""
    _, excluded = _v5_partition(entries)
    payload = cat.encode_ledger_g5(entries, seal_unknown=True)
    digest = Medium(store, MEDIUM_V5).write_ledger_g5_payload(payload)
    return digest, excluded


def initialize_business(
    store: Store,
    *,
    force: bool = False,
    contract: str = ROLLBACK_SAFE,
    initial_entries: Optional[List[cat.CatalogEntry]] = None,
) -> Dict[str, Any]:
    if contract not in CONTRACTS:
        raise BusinessError(f"未知服务合同: {contract!r}")
    bs = BusinessStore(store)
    if bs.exists() and not force:
        raise BusinessError(f"现场业务状态已存在: {bs.path}（--force 可重建）")

    entries = list(initial_entries) if initial_entries is not None else []
    state: Dict[str, Any] = {
        "schema": "museum-business-state/v1",
        "contract": contract,
        "catalog": [e.to_generic_dict() for e in entries],
        "seats": {
            # 馆内席 S、外借席 T，符合题目固定角色。
            "S": {"seat_id": "S", "seat_class": cat.SEAT_IN_HOUSE, "label": "馆内席 S"},
            "T": {"seat_id": "T", "seat_class": cat.SEAT_LENDING, "label": "外借席 T"},
        },
        "orders": {},
        "promotion": {"phase": PHASE_IDLE, "scheme": None, "power_loss_after": None},
        "trial_reads": [],
        "business_secret": secrets.token_hex(32),
        "next_business_seq": 1,
        "next_event_seq": 1,
        "events": [],
    }

    # 起点：五代兼容介质是唯一权威。可表达条目正常承载；五代无法表达的
    # 馆内条目以密封哨兵保留（条目在、内容不可读），绝不改写成公开。
    digest, excluded = _write_v5_compatible(store, entries)
    bs.authority.write(
        medium_id=MEDIUM_V5,
        generation=cat.GEN5,
        contract=contract,
        promoted=False,
        digest=digest,
        note="交接前：五代兼容簿是馆方交付的唯一权威介质",
    )
    bs.save(state)
    _bevent(
        store,
        state,
        "catalog_init",
        f"现场业务数据初始化：合同={contract}，唯一权威=五代兼容簿（{len(entries) - len(excluded)} 条可表达，"
        f"{len(excluded)} 条密封）。",
        sealed_entries=excluded,
        ledger_digest=digest,
    )
    bs.save(state)
    return state


# -- 目录与席位 -------------------------------------------------------------


def _entries(state: Dict[str, Any]) -> List[cat.CatalogEntry]:
    return [cat.CatalogEntry.from_generic_dict(d) for d in state["catalog"]]


def add_or_update_entry(
    store: Store, state: Dict[str, Any], entry: cat.CatalogEntry
) -> None:
    for idx, raw in enumerate(state["catalog"]):
        if raw["catalog_id"] == entry.catalog_id:
            state["catalog"][idx] = entry.to_generic_dict()
            break
    else:
        state["catalog"].append(entry.to_generic_dict())
    bs = BusinessStore(store)
    _bevent(
        store,
        state,
        "catalog_updated",
        f"目录变更：{entry.catalog_id} 状态={entry.access}。",
        catalog_id=entry.catalog_id,
        access=entry.access,
    )
    bs.save(state)


def add_seat(
    store: Store, state: Dict[str, Any], seat_id: str, seat_class: str, label: str = ""
) -> None:
    if seat_class not in (cat.SEAT_IN_HOUSE, cat.SEAT_LENDING):
        raise BusinessError(f"席位类别只能是 IN_HOUSE 或 LENDING: {seat_class!r}")
    state["seats"][seat_id] = {
        "seat_id": seat_id,
        "seat_class": seat_class,
        "label": label or seat_id,
    }
    BusinessStore(store).save(state)


def reassign_seat(
    store: Store, state: Dict[str, Any], seat_id: str, seat_class: str
) -> Dict[str, Any]:
    """独立改变客户席号身份（不触碰活动槽），用于分开记账的那次验证。"""
    if seat_id not in state["seats"]:
        raise BusinessError(f"未知席位: {seat_id}")
    if seat_class not in (cat.SEAT_IN_HOUSE, cat.SEAT_LENDING):
        raise BusinessError(f"席位类别只能是 IN_HOUSE 或 LENDING: {seat_class!r}")
    old = state["seats"][seat_id]["seat_class"]
    state["seats"][seat_id]["seat_class"] = seat_class
    bs = BusinessStore(store)
    _bevent(
        store,
        state,
        "seat_reassigned",
        f"席位 {seat_id} 身份 {old}→{seat_class}；只改客户席号，不动活动槽。",
        seat_id=seat_id,
        old_class=old,
        new_class=seat_class,
    )
    bs.save(state)
    return state["seats"][seat_id]


# -- 程序代次（只读真实活动槽）---------------------------------------------


def running_generation(ctl_state: Dict[str, Any], machine_id: str) -> int:
    machine = ctl_state["machines"][machine_id]
    slot = machine["slots"][machine["active_slot"]]
    return int(slot["generation"])


def _machine_running(store: Store, machine_id: str) -> int:
    return running_generation(store.load(), machine_id)


# -- 试运行读取（不构成出件）-----------------------------------------------


def prepare_trial_ledger(store: Store, state: Dict[str, Any]) -> str:
    """把六代新制簿写到介质上供试运行显示；权威指针保持不变。"""
    medium_v6 = Medium(store, MEDIUM_V6)
    digest = medium_v6.write_ledger_g6(_entries(state))
    promo = state["promotion"]
    promo["phase"] = PHASE_G6_WRITTEN
    bs = BusinessStore(store)
    _bevent(
        store,
        state,
        "transfer_g6_written",
        "六代新制簿已落盘（含馆内阅览）；尚未成为权威，试运行可显示但不能确认出件。",
        ledger_digest=digest,
    )
    bs.save(state)
    return digest


def trial_read(
    store: Store,
    state: Dict[str, Any],
    *,
    machine_id: str,
    catalog_id: str,
    seat_id: str,
) -> Dict[str, Any]:
    """六代试运行里让新目录"变得可读"，但未转正前不产生真实账。"""
    authority = BusinessStore(store).authority.read() or {}
    if authority.get("promoted"):
        raise BusinessError("权威已转正；试运行显示入口仅在转正前可用，正式读取请走订单入口")
    gen = _machine_running(store, machine_id)
    if gen < cat.GEN6:
        raise BusinessError(f"试运行读取需要第六代程序当班，{machine_id} 当前实际运行第 {gen} 代")
    entry = cat.find_entry(_entries(state), catalog_id)
    if entry is None:
        raise BusinessError(f"目录中没有展目: {catalog_id}")
    seat = state["seats"].get(seat_id)
    if not seat:
        raise BusinessError(f"未知席位: {seat_id}")

    # 试运行读的是新制簿草稿（六代介质），但结果只标记为"仅试显示"。
    medium_v6 = Medium(store, MEDIUM_V6)
    if not medium_v6.exists():
        raise BusinessError("六代新制簿尚未写出，请先 prepare_trial_ledger")
    draft = medium_v6.read_for(cat.GEN6, cat.GEN6)
    draft_entry = cat.find_entry(draft, catalog_id) or entry
    decision = cat.decide_access(
        draft_entry,
        seat_class=seat["seat_class"],
        running_generation=cat.GEN6,
        medium_generation=cat.GEN6,
    )
    record = {
        "kind": TRIAL_DISPLAY,
        "machine": machine_id,
        "catalog_id": catalog_id,
        "seat_id": seat_id,
        "seat_class": seat["seat_class"],
        "decision": decision.result,
        "reason": decision.reason,
        "promoted": False,
        "at": utc_now(),
    }
    state.setdefault("trial_reads", []).append(record)
    bs = BusinessStore(store)
    _bevent(
        store,
        state,
        "trial_display",
        f"试运行仅显示 {catalog_id} 给 {seat_id}：{decision.result}；未转正，不生成签回单。",
        display_kind=record["kind"],
        machine_id=machine_id,
        catalog_id=catalog_id,
        seat_id=seat_id,
        decision=decision.result,
        promoted=False,
    )
    bs.save(state)
    return record


# -- 订单与签回单 -----------------------------------------------------------


def _next_seq(state: Dict[str, Any]) -> int:
    seq = int(state.get("next_business_seq", 1))
    state["next_business_seq"] = seq + 1
    return seq


def _sign_receipt(state: Dict[str, Any], receipt: Dict[str, Any]) -> Dict[str, Any]:
    secret = state["business_secret"]
    receipt["signature"] = sign_payload(secret, receipt)
    return receipt


def place_order(
    store: Store,
    state: Dict[str, Any],
    *,
    order_id: str,
    machine_id: str,
    catalog_id: str,
    seat_id: str,
) -> Dict[str, Any]:
    """客户从正常业务入口下单；按已选合同决定承接或明确未承接。"""
    if not order_id:
        raise BusinessError("订单必须有 order_id")
    existing = state["orders"].get(order_id)
    if existing is not None:
        # 幂等：同一单重复提交返回既有结论，不双发、不改写历史。
        return existing

    entry = cat.find_entry(_entries(state), catalog_id)
    if entry is None:
        raise BusinessError(f"目录中没有展目: {catalog_id}")
    seat = state["seats"].get(seat_id)
    if not seat:
        raise BusinessError(f"未知席位: {seat_id}")

    contract = state["contract"]
    seq = _next_seq(state)

    # 保回退合同：五代无法无损表达的馆内阅览，必须明确未承接。
    if contract == ROLLBACK_SAFE and entry.access == cat.IN_LIBRARY:
        decline = {
            "order_id": order_id,
            "seq": seq,
            "machine": machine_id,
            "catalog_id": catalog_id,
            "seat_id": seat_id,
            "status": DECLINED,
            "contract": contract,
            "reason": "保回退合同只承接五代可无损表达的业务；馆内阅览明确未承接（不降级为公开）",
            "at": utc_now(),
        }
        state["orders"][order_id] = decline
        bs = BusinessStore(store)
        _bevent(
            store,
            state,
            "order_declined",
            f"订单 {order_id}（馆内阅览 {catalog_id}）按保回退合同明确未承接。",
            **decline,
        )
        bs.save(state)
        return decline

    return _fulfill(store, state, order_id, machine_id, catalog_id, seat, entry, seq)


def _fulfill(
    store: Store,
    state: Dict[str, Any],
    order_id: str,
    machine_id: str,
    catalog_id: str,
    seat: Dict[str, Any],
    entry: cat.CatalogEntry,
    seq: int,
) -> Dict[str, Any]:
    """真正兑现一笔权利：以权威介质 + 真实活动槽做纯本地判定。"""
    bs = BusinessStore(store)
    authority = bs.authority.read()
    if not authority:
        raise BusinessError("缺少权威指针，无法办理业务")
    authority_generation = int(authority["ledger_generation"])
    authority_medium_id = authority["medium_id"]

    running_gen = _machine_running(store, machine_id)
    medium = Medium(store, authority_medium_id)
    # 旧工作台断网后独自拿走权威介质，按自己的程序代次离线读取。
    readable = medium.read_for(running_gen, authority_generation)
    read_entry = cat.find_entry(readable, catalog_id)
    if read_entry is None:
        raise BusinessError(f"权威介质上找不到展目 {catalog_id}")

    decision = cat.decide_access(
        read_entry,
        seat_class=seat["seat_class"],
        running_generation=running_gen,
        medium_generation=authority_generation,
    )
    if not decision.allowed:
        decline = {
            "order_id": order_id,
            "seq": seq,
            "machine": machine_id,
            "catalog_id": catalog_id,
            "seat_id": seat["seat_id"],
            "status": DECLINED,
            "contract": state["contract"],
            "reason": f"权威介质访问判定拒绝：{decision.reason}",
            "at": utc_now(),
        }
        state["orders"][order_id] = decline
        _bevent(
            store,
            state,
            "order_declined",
            f"订单 {order_id} 被权威判定拒绝：{decision.reason}",
            **decline,
        )
        bs.save(state)
        return decline

    receipt = {
        "schema": "museum-business-receipt/v1",
        "receipt_id": f"BR-{seq:04d}",
        "order_id": order_id,
        "machine": machine_id,
        "catalog_id": catalog_id,
        "seat_id": seat["seat_id"],
        "seat_class": seat["seat_class"],
        "running_generation": running_gen,
        "authority_medium": authority_medium_id,
        "authority_generation": authority_generation,
        "access": entry.access,
        "status": FULFILLED,
        "contract": state["contract"],
        "content_digest": _content_digest(entry),
        "at": utc_now(),
    }
    _sign_receipt(state, receipt)
    state["orders"][order_id] = receipt
    _bevent(
        store,
        state,
        "order_fulfilled",
        f"订单 {order_id} 已兑现并签发 {receipt['receipt_id']}：{catalog_id} → {seat['seat_id']}。",
        **{k: v for k, v in receipt.items() if k != "signature"},
    )
    bs.save(state)
    return receipt


def _content_digest(entry: cat.CatalogEntry) -> str:
    return sha256_bytes("\x1f".join([entry.catalog_id, entry.title, entry.access]).encode("utf-8"))


def get_order(state: Dict[str, Any], order_id: str) -> Dict[str, Any]:
    if order_id not in state["orders"]:
        raise BusinessError(f"没有订单: {order_id}")
    return state["orders"][order_id]


# -- 权威介质交接（转账，崩溃安全）-----------------------------------------


def _power_cut(when: Optional[str], expected: str) -> None:
    if when == expected:
        raise PowerCut(expected)


def promote_authority(
    store: Store,
    state: Dict[str, Any],
    *,
    scheme: str,
    power_loss_after: Optional[str] = None,
) -> Dict[str, Any]:
    """把唯一权威从五代兼容簿转到六代新制簿（NEW_LEDGER 路线）。

    阶段全部落盘，权威指针最后原子切换；中途掉电重启后旧权威仍有效，
    已兑现的权利不丢、不双发。
    """
    if scheme not in (ROLLBACK_SAFE, NEW_LEDGER):
        raise BusinessError(f"未知交接方案: {scheme!r}")
    promo = state["promotion"]
    if promo.get("phase") == PHASE_COMMITTED:
        return promo
    bs = BusinessStore(store)
    entries = _entries(state)
    promo["scheme"] = scheme
    promo["power_loss_after"] = power_loss_after

    if scheme == ROLLBACK_SAFE:
        # 保回退：权威始终留在五代兼容簿；馆内条目只能以密封哨兵存在，
        # 含馆内阅览的新簿永远不被转正。
        digest, excluded = _write_v5_compatible(store, entries)
        promo["phase"] = PHASE_COMMITTED
        bs.authority.write(
            medium_id=MEDIUM_V5,
            generation=cat.GEN5,
            contract=ROLLBACK_SAFE,
            promoted=False,
            digest=digest,
            note="保回退：唯一权威保留为五代兼容簿；馆内阅览始终未承接",
        )
        _bevent(
            store,
            state,
            "authority_kept_v5",
            "保回退合同：权威不转出，旧台离线可办的只有五代可表达业务。",
            sealed_entries=excluded,
            digest=digest,
        )
        bs.save(state)
        return promo

    # NEW_LEDGER：准备六代新制簿。
    promo["phase"] = PHASE_PREPARED
    _bevent(
        store,
        state,
        "transfer_prepared",
        "交接开始：准备六代新制簿；旧五代兼容簿此刻仍是唯一权威。",
    )
    bs.save(state)
    _power_cut(power_loss_after, PHASE_PREPARED)

    digest6 = prepare_trial_ledger(store, state)  # 落盘到 g6_written
    _power_cut(power_loss_after, PHASE_G6_WRITTEN)

    # 冻结旧簿：此后拒绝再向五代兼容簿写入含新权利的"等效"副本。
    medium_v5 = Medium(store, MEDIUM_V5)
    digest5 = medium_v5.ledger_digest(cat.GEN5)
    promo["phase"] = PHASE_V5_FROZEN
    promo["frozen_v5_digest"] = digest5
    _bevent(
        store,
        state,
        "transfer_v5_frozen",
        "五代兼容簿冻结：不再生成自称与新簿等效的副本；权威指针尚未切换。",
        frozen_v5_digest=digest5,
    )
    bs.save(state)
    _power_cut(power_loss_after, PHASE_V5_FROZEN)

    # 原子切换唯一权威指针——这是开发者划定的交接边界。
    bs.authority.write(
        medium_id=MEDIUM_V6,
        generation=cat.GEN6,
        contract=NEW_LEDGER,
        promoted=True,
        digest=digest6,
        note="转正：六代新制簿成为唯一权威介质",
    )
    promo["phase"] = PHASE_COMMITTED
    promo["promoted_at"] = utc_now()
    _bevent(
        store,
        state,
        "authority_promoted",
        "唯一权威已原子切换到六代新制簿；这是唯一的交接边界，试运行显示不算交接。",
        medium_id=MEDIUM_V6,
        ledger_digest=digest6,
    )
    bs.save(state)
    return promo


def resume_promotion(store: Store, state: Dict[str, Any]) -> Dict[str, Any]:
    """掉电重开后按持久阶段接续；权威指针未切换前一切仍以旧权威为准。"""
    promo = state["promotion"]
    if promo.get("phase") in (PHASE_IDLE, PHASE_COMMITTED):
        return promo
    scheme = promo.get("scheme") or NEW_LEDGER
    # 续跑不再注入掉电，确保能走到原子切换。
    return promote_authority(store, state, scheme=scheme, power_loss_after=None)


def authority_snapshot(store: Store) -> Dict[str, Any]:
    snap = BusinessStore(store).authority.read()
    if not snap:
        raise BusinessError("权威指针不存在")
    return snap


def export_v5_equivalent(store: Store, state: Dict[str, Any]) -> Dict[str, Any]:
    """旧台请求一份自称等效的五代账簿；有馆内阅览权利时必须拒绝。"""
    return cat.export_v5_equivalent(_entries(state))


def offline_view(
    store: Store,
    state: Dict[str, Any],
    *,
    machine_id: str,
    catalog_id: str,
) -> Dict[str, Any]:
    """模拟旧/新工作台断网后独自拿走权威介质、按自身程序代次读取一条目。"""
    running_gen = _machine_running(store, machine_id)
    authority = authority_snapshot(store)
    medium = Medium(store, authority["medium_id"])
    readable = medium.read_for(running_gen, int(authority["ledger_generation"]))
    entry = cat.find_entry(readable, catalog_id)
    if entry is None:
        raise BusinessError(f"权威介质上没有展目: {catalog_id}")
    return {
        "machine": machine_id,
        "running_generation": running_gen,
        "authority_medium": authority["medium_id"],
        "authority_generation": authority["ledger_generation"],
        "catalog_id": catalog_id,
        "raw_access": entry.access,
        "sealed": entry.sealed,
        "readable": not entry.sealed,
    }
