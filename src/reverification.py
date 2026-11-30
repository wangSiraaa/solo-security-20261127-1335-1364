"""双端复验调度核心（离线教具，纯标准库）。

模型：同一只可携行参考件 + 两侧回条台 + 单一模拟测量端口。

  - 回条台：每侧各一个，互不干扰；某工单在其一侧的「发收」步占用本站
    回条台，读出该线损耗区间。发收后该侧终端需要真实恢复间隔才能再测。
  - 参考件：全场只有一只，任何「核参考件」步都必须独占它；校准版本、
    借用窗口（该线可借参考件的时隙区间）由校准材料决定。
  - 测量端口：一次只有一个读数，同格不能并发两笔。

两张工单：甲站先「发收」后「核参考件」；乙站恰好相反。甲先到场但比预约
晚 `arrival_delay_slots` 格；双方截止前各有 `grace_slots` 格宽限。

两种办理方案（题目要求「选一路」）：

  joint_commitment（提前联合承诺，本次选定）
     先把整组占位作为一次可恢复提交（transaction）；参加的两台（甲/乙）
     都确认后才使全单生效。任一拒绝 -> 整体不生效、恢复现场。调度阶段即
     计算好「甲晚到」与「先归还后领用」的先后，故甲迟到不会拖住尚未见过
     甲的乙；代价是原子性（要么都办、要么都不办）。

  incremental（分次受理）
     两张单各自独立受理；二者必须按同一资源次序领用有限期的占位。失败
     须归还本单已取得的占用并「及时重新受理」。可部分成功，但要防止两单
     互相占住对方要用的最后一件器材（本例即唯一参考件）造成死锁。

两种方案都在 `OccupancyLedger` 上记录每个资源的 [start,end] 占用时段，
并为每单产出逐格测量日志（哪一格、哪条线、读数区间），可在重开工具后独立
查询（`query_slot`/`query_line`），办理结果本身不依赖日志。
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

# 资源标识
PORT = "measurement_port"
REF = "reference_part"
RECEIPT = {"A": "receipt_station_A", "B": "receipt_station_B"}

SCHEME_JOINT = "joint_commitment"
SCHEME_INCREMENTAL = "incremental"


# --------------------------------------------------------------------------
# 输入模型
# --------------------------------------------------------------------------
@dataclass
class WorkOrder:
    order_id: str
    station_end: str                 # A / B
    line: str                        # R1 / R2
    steps: List[str]                 # ["send_recv","reference"] 或反过来
    booked_start_slot: int
    arrival_delay_slots: int
    deadline_slot: int
    grace_slots: int
    materials_complete: bool
    recovery_after_send_recv_slots: int = 0

    @property
    def arrival_slot(self) -> int:
        """实际到场（可开始）时隙 = 预约 + 迟到。"""
        return self.booked_start_slot + self.arrival_delay_slots

    @property
    def effective_deadline(self) -> int:
        """含宽限的最终截止（含）。"""
        return self.deadline_slot + self.grace_slots


@dataclass
class RefCalibration:
    """参考件校准材料：版本、全场借用窗口、按线的借用窗口覆盖。"""
    version: str
    open_slot: int
    close_slot: int
    by_line: Dict[str, Tuple[int, int]] = field(default_factory=dict)

    @classmethod
    def from_json(cls, ref: dict) -> "RefCalibration":
        bw = ref.get("borrowing_window", {"open_slot": 0, "close_slot": 10 ** 9})
        by_line = {
            k: (int(v[0]), int(v[1]))
            for k, v in (ref.get("borrowing_window_by_line") or {}).items()
        }
        return cls(
            version=ref.get("calibration_version", "unversioned"),
            open_slot=int(bw["open_slot"]),
            close_slot=int(bw["close_slot"]),
            by_line=by_line,
        )

    def window_for(self, line: str) -> Tuple[int, int]:
        """该线可借参考件的时隙区间（含端点）。按线覆盖优先。"""
        if line in self.by_line:
            return self.by_line[line]
        return (self.open_slot, self.close_slot)


# --------------------------------------------------------------------------
# 占用账本与测量日志
# --------------------------------------------------------------------------
class OccupancyLedger:
    """记录离散时隙上的资源占用；时段一律为闭合区间 [start,end]。"""

    def __init__(self) -> None:
        self.entries: List[dict] = []

    def free(self, resource: str, start: int, end: int) -> bool:
        for e in self.entries:
            if e["resource"] != resource:
                continue
            if not (end < e["start"] or start > e["end"]):
                return False
        return True

    def add(self, resource: str, start: int, end: int, order_id: str,
            purpose: str) -> None:
        assert self.free(resource, start, end), \
            f"资源 {resource} 在 [{start},{end}] 已被占用"
        self.entries.append(
            {"resource": resource, "start": start, "end": end,
             "order_id": order_id, "purpose": purpose}
        )

    def release_order(self, order_id: str) -> List[dict]:
        """归还某单已取得的全部占用（失败补偿），返回被释放的条目。"""
        freed = [e for e in self.entries if e["order_id"] == order_id]
        self.entries = [e for e in self.entries if e["order_id"] != order_id]
        return freed

    def as_list(self) -> List[dict]:
        return sorted(self.entries, key=lambda e: (e["resource"], e["start"]))


# --------------------------------------------------------------------------
# 核心：在账本/日志/既有占用上为两张工单排期
# --------------------------------------------------------------------------
@dataclass
class Placement:
    order_id: str
    ok: bool
    steps: List[dict] = field(default_factory=list)   # 每步 {step,slot,resource,...}
    journal: List[dict] = field(default_factory=list)  # 本单成功时产生的测量记录
    failure: Optional[str] = None


def _occupied_by_compliance(resource: str, window: Tuple[int, int],
                            compliance: Optional[dict]) -> bool:
    if not compliance:
        return False
    if compliance.get("station_end") is None:
        return False
    return (
        resource == RECEIPT.get(compliance["station_end"])
        and not (window[1] < compliance["window"][0]
                 or window[0] > compliance["window"][1])
    )


def _schedule_steps(
    order: WorkOrder,
    cal: RefCalibration,
    sold_ref: set,
    ledger: OccupancyLedger,
    compliance: Optional[dict],
    readings: Dict[str, Tuple[float, float]],
    commit_partial: bool = False,
) -> Placement:
    """尝试为一单在其到场后的最早可行格排下全部步骤。

    事务性：账本用影子副本试排，测量写进本单私有日志；全部步骤成功才把
    占用并入真实账本。失败时：
      - commit_partial=False（联合承诺）：什么都不提交（整体回滚）；
      - commit_partial=True（分次受理）：把已取得的**部分**占用并入真实账本，
        供调用方作为「未完成那单的占用」显式归还，体现补偿语义。
    """
    shadow = OccupancyLedger()
    shadow.entries = [dict(e) for e in ledger.entries]

    # 参考件对「已售出时段」也视为被占用
    for s in sold_ref:
        shadow.entries.append({"resource": REF, "start": s, "end": s,
                               "order_id": "__sold__", "purpose": "已售器材时段"})

    steps_out: List[dict] = []
    local_journal: List[dict] = []
    # 到场门：不早于实际到场
    cursor = order.arrival_slot

    def _fail(msg: str) -> Placement:
        if commit_partial:
            for e in shadow.entries:
                if e["order_id"] == order.order_id:
                    ledger.add(e["resource"], e["start"], e["end"],
                               e["order_id"], e["purpose"])
        return Placement(order.order_id, False, steps_out,
                         journal=local_journal, failure=msg)

    for step in order.steps:
        if step == "send_recv":
            resource = RECEIPT[order.station_end]
            # 发收：占用本站回条台 + 唯一测量端口（读数从端口取）
            slot = cursor
            while True:
                ok = (not _occupied_by_compliance(resource, (slot, slot), compliance)
                      and shadow.free(resource, slot, slot)
                      and shadow.free(PORT, slot, slot))
                if ok:
                    break
                if slot > order.effective_deadline:
                    return _fail(f"{order.station_end} 站回条台/测量端口在截止前无空闲格")
                slot += 1
            shadow.add(resource, slot, slot, order.order_id, "发收：读该线损耗区间")
            shadow.add(PORT, slot, slot, order.order_id, "发收：模拟端口读数")
            local_journal.append({
                "slot": slot, "line": order.line, "order_id": order.order_id,
                "kind": "send_recv", "reading_db": list(readings[order.line]),
                "resource": resource,
            })
            steps_out.append({"step": "send_recv", "slot": slot,
                              "resource": resource, "line": order.line,
                              "reading_db": list(readings[order.line])})
            cursor = slot + 1 + order.recovery_after_send_recv_slots

        elif step == "reference":
            # 核参考件须独占参考件，且落在该线的借用窗口内；同格还要占用端口
            lo, hi = cal.window_for(order.line)
            slot = max(cursor, lo)
            placed = False
            while slot <= hi:
                if (shadow.free(REF, slot, slot)
                        and shadow.free(PORT, slot, slot)):
                    shadow.add(REF, slot, slot, order.order_id,
                               f"核参考件（{cal.version}）")
                    shadow.add(PORT, slot, slot, order.order_id,
                               "核参考件：模拟端口读数")
                    local_journal.append({
                        "slot": slot, "line": order.line,
                        "order_id": order.order_id, "kind": "reference",
                        "reading_db": list(readings["reference"]), "resource": REF,
                    })
                    steps_out.append({"step": "reference", "slot": slot,
                                      "resource": REF, "line": order.line,
                                      "calibration_version": cal.version,
                                      "borrow_window": [lo, hi],
                                      "reading_db": list(readings["reference"])})
                    placed = True
                    break
                slot += 1
            if not placed:
                return _fail(f"{order.line} 参考件借用窗口 [{lo},{hi}] 内无可用格"
                             "（唯一参考件被占用或超出借用窗口）")
            cursor = slot + 1
        else:
            return _fail(f"未知步骤 {step}")

    # 全部步骤须在含宽限的截止前完成
    last_slot = max(s["slot"] for s in steps_out)
    if last_slot > order.effective_deadline:
        return _fail(f"最后一步在 {last_slot} 格，晚于含宽限截止 "
                     f"{order.effective_deadline}")

    # 提交：本单占用并入真实账本
    for e in shadow.entries:
        if e["order_id"] == order.order_id:
            ledger.add(e["resource"], e["start"], e["end"],
                       e["order_id"], e["purpose"])
    return Placement(order.order_id, True, steps_out, journal=local_journal)


def _resource_key(order: WorkOrder, cal: RefCalibration) -> Tuple:
    """同一资源次序：按参考件借用窗口、到场先后排定领用顺序。"""
    return (cal.window_for(order.line)[0], order.arrival_slot, order.order_id)


# --------------------------------------------------------------------------
# 方案一：提前联合承诺（原子两阶段提交）
# --------------------------------------------------------------------------
def run_joint_commitment(
    orders: List[WorkOrder],
    cal: RefCalibration,
    sold_ref: set,
    readings: Dict[str, Tuple[float, float]],
    compliance: Optional[dict] = None,
    confirmations: Optional[Dict[str, bool]] = None,
) -> dict:
    """整组占位作为一次可恢复提交；参加的两台都确认后才使全单生效。

    两阶段：prepare（在共享账本上试排整组，产出各单占位）→ 各台确认 →
    commit（全部确认才落账；任一未确认则恢复现场、整体不生效）。
    `confirmations` 缺省视为全部确认；可用它模拟某一台拒绝。
    """
    ledger = OccupancyLedger()
    # 按资源次序排定（甲的迟到已计入 arrival_slot，故不会拖住乙）
    ordered = sorted(orders, key=lambda o: _resource_key(o, cal))
    placements = [
        _schedule_steps(o, cal, sold_ref, ledger, compliance, readings)
        for o in ordered
    ]
    # ---- prepare 阶段的确认投票（每台对整组占位表态）----
    confirmations = confirmations or {o.order_id: True for o in orders}
    votes = {o.order_id: bool(confirmations.get(o.order_id, True)) for o in orders}
    schedule_ok = all(p.ok for p in placements)
    confirmed = schedule_ok and all(votes.values())

    if not confirmed:
        # 整体不生效：恢复现场（归还所有已提交占用），不签发任何测量记录
        failed = [p.failure for p in placements if not p.ok]
        rejects = [oid for oid, v in votes.items() if not v]
        ledger.entries = []
        return {
            "scheme": SCHEME_JOINT,
            "phase_reached": "recovered",
            "committed": False,
            "placements": [p.__dict__ for p in placements],
            "occupancy": [],
            "journal": [],
            "recovered": True,
            "confirmation_votes": votes,
            "failure": failed,
            "note": ("联合承诺未获全部确认，整体不生效并恢复现场"
                     + (f"（拒绝：{rejects}）" if rejects else "")),
        }
    journal = [e for p in placements for e in p.journal]
    return {
        "scheme": SCHEME_JOINT,
        "phase_reached": "committed",
        "committed": True,
        "placements": [p.__dict__ for p in placements],
        "occupancy": ledger.as_list(),
        "journal": journal,
        "recovered": False,
        "confirmation_votes": votes,
        "failure": [],
        "note": "两台均确认，整单生效；占用已落账",
    }


# --------------------------------------------------------------------------
# 方案二：分次受理（可部分成功，但须防死锁、失败归还并重新受理）
# --------------------------------------------------------------------------
def run_incremental(
    orders: List[WorkOrder],
    cal: RefCalibration,
    sold_ref: set,
    readings: Dict[str, Tuple[float, float]],
    compliance: Optional[dict] = None,
    max_retries: int = 8,
) -> dict:
    """两单分次登记，按同一资源次序领用有限期占位；失败归还本单占用并重受理。"""
    ledger = OccupancyLedger()
    journal: List[dict] = []
    ordered = sorted(orders, key=lambda o: _resource_key(o, cal))
    results: Dict[str, dict] = {o.order_id: {"done": False} for o in orders}
    attempts = 0

    while any(not r["done"] for r in results.values()) and attempts < max_retries:
        attempts += 1
        progressed = False
        for o in ordered:
            if results[o.order_id]["done"]:
                continue
            p = _schedule_steps(o, cal, sold_ref, ledger, compliance, readings,
                                commit_partial=True)
            if p.ok:
                journal.extend(p.journal)
                results[o.order_id] = {
                    "done": True, "steps": p.steps, "attempt": attempts,
                    "occupancy": [e for e in ledger.as_list()
                                  if e["order_id"] == o.order_id],
                }
                progressed = True
            else:
                # 失败：先归还本单已取得的（部分）占用，再「及时重新受理」
                partial = [e for e in ledger.as_list()
                           if e["order_id"] == o.order_id]
                freed = ledger.release_order(o.order_id)
                results[o.order_id] = {
                    "done": False, "attempt": attempts, "failure": p.failure,
                    "returned_occupancy": partial or freed, "requeued": True,
                }
        if not progressed:
            # 无可推进：判定为互相占住，停止并归还全部，避免死锁
            break

    all_done = all(r["done"] for r in results.values())
    if not all_done:
        for o in orders:
            ledger.release_order(o.order_id)
        journal = [e for e in journal
                   if results.get(e["order_id"], {}).get("done")]
    return {
        "scheme": SCHEME_INCREMENTAL,
        "committed": all_done,
        "results": results,
        "occupancy": ledger.as_list(),
        "journal": journal,
        "attempts": attempts,
        "deadlock_avoided": not all_done,
        "note": ("分次受理：按同一资源次序领用，失败归还本单占用并重新受理"
                 if all_done else
                 "分次受理：资源次序冲突无可推进，归还占用，避免互相占住"),
    }


# --------------------------------------------------------------------------
# 复验要求：交设备岗的正式单据
# --------------------------------------------------------------------------
def probe_order(
    order: WorkOrder,
    cal: RefCalibration,
    sold_ref: set,
    readings: Dict[str, Tuple[float, float]],
    compliance: Optional[dict] = None,
) -> dict:
    """单独试排一单（空账本），仅供诊断它自身是否可行及失败原因。"""
    p = _schedule_steps(order, cal, sold_ref, OccupancyLedger(), compliance,
                        readings)
    return {"ok": p.ok, "failure": p.failure, "steps": p.steps}


def issue_requirement(
    orders: List[WorkOrder],
    cal: RefCalibration,
    scheme_result: dict,
    sold_ref: Optional[set] = None,
    readings: Optional[Dict[str, Tuple[float, float]]] = None,
    compliance: Optional[dict] = None,
) -> dict:
    """把选定方案的排期转成可交设备岗的「复验要求」。

    对每一张工单说清楚三件事：
      1. 所用参考件的校正版本（calibration_version）；
      2. 借用窗口（该线可借参考件的时隙区间）；
      3. 需要空等几格（bounded_idle_slots，即从到场到第一步之间的空等，
         以及发收后为恢复而必须空出的格数）。
    """
    if "placements" in scheme_result:
        by_id = {p["order_id"]: p for p in scheme_result["placements"]}
    else:  # 分次受理：从各单 results 还原步骤
        by_id = {
            oid: {"ok": r["done"], "steps": r.get("steps", [])}
            for oid, r in scheme_result["results"].items()
        }
    # 提前联合承诺是原子的：整单未获全部确认则任何一单都不得生效
    batch_committed = scheme_result.get("committed", True)
    atomic = scheme_result.get("scheme") == SCHEME_JOINT
    requirements = []
    for o in orders:
        p = by_id.get(o.order_id, {})
        lo, hi = cal.window_for(o.line)
        first_slot = min((s["slot"] for s in p.get("steps", [])), default=None)
        bounded_idle = None if first_slot is None else first_slot - o.arrival_slot
        feasible = (
            bool(p.get("ok"))
            and o.materials_complete
            and (batch_committed or not atomic)
        )
        # 单独立可行性诊断：空账本只排它自己，把「谁不可行、为什么」说清
        probe = None
        if sold_ref is not None and readings is not None:
            probe = probe_order(o, cal, sold_ref, readings, compliance)
        entry = {
            "order_id": o.order_id,
            "line": o.line,
            "station_end": o.station_end,
            "step_order": o.steps,
            "calibration_version": cal.version,
            "borrow_window": [lo, hi],
            "booked_start_slot": o.booked_start_slot,
            "arrival_delay_slots": o.arrival_delay_slots,
            "arrival_slot": o.arrival_slot,
            "deadline_slot": o.deadline_slot,
            "grace_slots": o.grace_slots,
            "effective_deadline": o.effective_deadline,
            "bounded_idle_slots": bounded_idle,
            "recovery_idle_slots": o.recovery_after_send_recv_slots,
            "materials_complete": o.materials_complete,
            "planned_steps": p.get("steps", []),
            "feasible": feasible,
            "batch_committed": batch_committed,
        }
        if probe is not None:
            entry["individually_feasible"] = probe["ok"]
            entry["individual_failure"] = probe["failure"]
        if not o.materials_complete:
            entry["infeasible_reason"] = "材料不齐"
        elif probe is not None and not probe["ok"]:
            entry["infeasible_reason"] = probe["failure"]
        elif atomic and not batch_committed:
            entry["infeasible_reason"] = "联合承诺未获全部确认，整单不生效"
        requirements.append(entry)
    return {
        "scheme": scheme_result["scheme"],
        "calibration_version": cal.version,
        "requirements": requirements,
    }


# --------------------------------------------------------------------------
# 设备岗执行：归还/再领参考件，端口取读数，按申请分别签可复验结果
# --------------------------------------------------------------------------
def execute_at_equipment_post(
    requirement: dict,
    prior_state: dict,
    readings: Dict[str, Tuple[float, float]],
) -> dict:
    """设备岗凭复验要求安排参考件「先归还后领用」，从模拟端口取读数并签发。

    prior_state 携带：已售器材时段、独立到岗授权、已完成复验记录。重开工具
    后若某单已在 completed_verifications 中，则不重复签发（幂等）。

    参考件是全场唯一实物：设备岗按领用时刻排序，为每一单安排「前脚归还、
    后脚领用」——第 k 单在领用前一刻须先由上一位持有者归还到位，领用后自
    己在核参考件格再次归还（交还器材台）。实物按先后到位，两组各自拿到
    自己的测量记录。
    """
    auth = prior_state.get("on_duty_authorization", {})
    sold = set(prior_state.get("sold_ref_part_slots", []))
    completed = {(c["order_id"], c["calibration_version"])
                 for c in prior_state.get("completed_verifications", [])}

    # 先筛出可行且需签发的单，按参考件领用格排序（实物到位的先后）
    pending = []
    withheld = []
    for req in requirement["requirements"]:
        oid = req["order_id"]
        key = (oid, req["calibration_version"])
        if key in completed:
            withheld.append({"order_id": oid, "reason": "已完成复验记录，跳过重复签发"})
            continue
        if not auth.get("authorized", False):
            withheld.append({"order_id": oid, "reason": "无独立到岗授权"})
            continue
        if not req["feasible"]:
            withheld.append({"order_id": oid,
                             "reason": "复验要求不可行，无法安排参考件归还/再领"})
            continue
        lo, hi = req["borrow_window"]
        ref_slot = next((s["slot"] for s in req["planned_steps"]
                         if s["step"] == "reference"), None)
        if ref_slot is None or ref_slot > hi or ref_slot in sold:
            withheld.append({"order_id": oid,
                             "reason": "参考件借用窗口内无可领用格（跨过截止或已售）"})
            continue
        pending.append((ref_slot, lo, hi, req))

    pending.sort(key=lambda t: t[0])
    issued = []
    custody_chain = []
    prev_return: Optional[int] = None
    for ref_slot, lo, hi, req in pending:
        pick = ref_slot
        # 前脚归还、后脚领用：上一持有者须在本次领用之前归还到位
        if prev_return is not None and prev_return >= pick:
            # 上一单尚未归还，不得领用 —— 联合承诺下不应发生（调度已错开 REF 格）
            withheld.append({"order_id": req["order_id"],
                             "reason": "参考件上一持有者尚未归还，无法按先后到位领用"})
            continue
        node = {
            "order_id": req["order_id"],
            "picked_up_at_slot": pick,
            "returned_at_slot": pick,          # 核参考件后当格交还器材台
            "borrowed_from_returned_at_slot": prev_return,  # 前脚归还格
            "borrow_window": [lo, hi],
            "physical_order": len(custody_chain) + 1,
        }
        custody_chain.append(node)
        prev_return = pick
        issued.append({
            "order_id": req["order_id"],
            "line": req["line"],
            "calibration_version": req["calibration_version"],
            "reference_part": node,
            "measurements": [
                {"step": s["step"], "slot": s["slot"],
                 "reading_db": s["reading_db"]}
                for s in req["planned_steps"]
            ],
            "conclusion": "可复验",
            "issued_by": "设备岗（独立到岗授权）",
            "authorization_window": auth.get("valid_slot_window"),
        })

    return {
        "issued_results": issued,
        "withheld": withheld,
        "custody_chain": custody_chain,
        "completed_verifications": [
            {"order_id": r["order_id"], "calibration_version": r["calibration_version"]}
            for r in issued
        ],
    }


# --------------------------------------------------------------------------
# 持久化与重开后查询
# --------------------------------------------------------------------------
def write_report(path: str, report: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False, default=float)


def query_slot(report: dict, slot: int) -> List[dict]:
    """重开工具后查：某格真正测得了哪条线（基于持久化的测量日志）。"""
    return [e for e in report.get("journal", []) if e["slot"] == slot]


def query_line(report: dict, line: str) -> List[dict]:
    return [e for e in report.get("journal", []) if e["line"] == line]
