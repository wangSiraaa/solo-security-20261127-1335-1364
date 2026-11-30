"""馆内独立教育工坊：消费告示，执行可查挂起 / 领取；保管挂账。

工坊独立于检测席与输送段，它知道且仅知道：

* 每只实际袋子的到货顺序（实到回单）；
* 送料去向（来自核算席版本 / 段边界停用范围，均须可验签）；
* 清洁执行事实（回执 vs 待清洁登记的区别由上游签名保证）；
* 课程所需材料与有效课程委托。

硬规则：

* 裁决不是 CLEAR 的袋子，即使持有课程委托也不得领取；
* 隔离库不得把自己随后记录成“已领”的 AFFECTED/UNRESOLVED 袋子伪装成
  实物已收回——未回收件一律登记为“尚待发回”，保管人凭原告示可查；
* 领取必须对应一笔同轮、材料匹配且在有效期内的课程委托。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

from .model import Route, Verdict


@dataclass(frozen=True)
class CourseRequest:
    """一笔课程材料委托（领用申请）。"""

    request_id: str
    round_id: str
    material: str
    qty: int
    valid: bool = True                 # 委托本身是否有效（签章/时效）
    material_of_bag: Optional[str] = None  # 供工坊核对的袋载材料


@dataclass(frozen=True)
class Arrival:
    bag_id: str
    order: int                         # 到货顺序
    round_id: str
    material: str


@dataclass(frozen=True)
class LedgerEntry:
    """工坊挂账的一行：每个动作都留下可复核状态。"""

    bag_id: str
    state: str                         # held / released / pending_return
    basis_version: str
    notice_id: Optional[str]
    reason: str
    request_id: Optional[str] = None


class Workshop:
    def __init__(self, name: str = "WORKSHOP-W1") -> None:
        self.name = name
        self.arrivals: Dict[str, Arrival] = {}
        self._order = 0
        self.entries: Dict[str, LedgerEntry] = {}
        self._custodian_sessions: List[Tuple[str, str]] = []  # (保管员, 告示id)

    # ---- 到货 -------------------------------------------------------------
    def record_arrival(self, bag_id: str, round_id: str, material: str) -> Arrival:
        self._order += 1
        arr = Arrival(bag_id, self._order, round_id, material)
        self.arrivals[bag_id] = arr
        return arr

    def arrival_order(self) -> Tuple[str, ...]:
        return tuple(b for b, _ in sorted(self.arrivals.items(), key=lambda kv: kv[1].order))

    # ---- 消费核算结果：挂起 / 可领 ----------------------------------------
    def consume(self, bag_id: str, verdict: Verdict, basis_version: str,
                notice_id: Optional[str], reason: Optional[str] = None) -> LedgerEntry:
        if verdict == Verdict.CLEAR:
            entry = LedgerEntry(bag_id, "releasable", basis_version, notice_id,
                                reason or "裁决 CLEAR，等待有效课程委托领取")
        else:
            # AFFECTED 与 UNRESOLVED 都挂起；UNRESOLVED 注明尚待发回。
            state = "pending_return" if verdict == Verdict.UNRESOLVED else "held"
            entry = LedgerEntry(bag_id, state, basis_version, notice_id,
                                reason or f"裁决 {verdict.value}，禁止领取")
        self.entries[bag_id] = entry
        return entry

    # ---- 领取（须有效同轮课程委托） --------------------------------------
    def claim(self, bag_id: str, req: CourseRequest) -> LedgerEntry:
        entry = self.entries.get(bag_id)
        arr = self.arrivals.get(bag_id)
        if entry is None or arr is None:
            raise KeyError(f"袋 {bag_id} 尚未到货或未消费告示")
        if entry.state != "releasable":
            # 关键：不许把挂起/待发回的袋子记成已领。
            return LedgerEntry(bag_id, entry.state, entry.basis_version, entry.notice_id,
                               f"拒绝领取：{entry.state}，课程委托不能覆盖隔离结论",
                               req.request_id)
        if not req.valid:
            return LedgerEntry(bag_id, "releasable", entry.basis_version, entry.notice_id,
                               "拒绝领取：课程委托无效/过期", req.request_id)
        if req.round_id != arr.round_id:
            return LedgerEntry(bag_id, "releasable", entry.basis_version, entry.notice_id,
                               f"拒绝领取：委托轮次 {req.round_id} 与实物轮次 {arr.round_id} 不符",
                               req.request_id)
        if req.material_of_bag is not None and req.material_of_bag != arr.material:
            return LedgerEntry(bag_id, "releasable", entry.basis_version, entry.notice_id,
                               "拒绝领取：袋载材料与委托材料不符", req.request_id)
        if req.material != arr.material:
            return LedgerEntry(bag_id, "releasable", entry.basis_version, entry.notice_id,
                               "拒绝领取：课程所需材料与本袋材料不符", req.request_id)
        out = LedgerEntry(bag_id, "released", entry.basis_version, entry.notice_id,
                          f"按委托 {req.request_id} 领取", req.request_id)
        self.entries[bag_id] = out
        return out

    # ---- 保管交接：凭原告示查未回收件 ------------------------------------
    def handover_query(self, custodian: str, notice_id: str,
                       verdict_by_bag: Dict[str, "Verdict"],
                       route_by_bag: Optional[Dict[str, "Route"]] = None) -> Dict[str, List[str]]:
        """另一保管员登录后，凭原告示把已到货袋分成可复核的几组。

        题目要求分清“**确定没过料斗**”与“**未取得完整经过依据**”两类，
        因此这里按路由证据细分，而不是只看一个 CLEAR 布尔：

        * ``bypass_confirmed``      有物理旁路凭单、确定没过料斗；
        * ``hopper_clean_cleared``  实际过过料斗，但被真实清洁回执隔开而可交
                                    （不得误并入“没过料斗”）；
        * ``affected_held``         同窗受影响、挂起待处理；
        * ``insufficient_grounds``  依据不足（UNKNOWN），尚待发回；
        * ``unrecovered``           后两类的并集：未回收件，绝不假装已收回。

        ``route_by_bag`` 缺省时无法区分前两组，保守地全部留在
        ``hopper_clean_cleared``，宁可少认“没过料斗”。
        """

        self._custodian_sessions.append((custodian, notice_id))
        groups = {
            "bypass_confirmed": [],
            "hopper_clean_cleared": [],
            "affected_held": [],
            "insufficient_grounds": [],
        }
        for bag_id in self.arrival_order():
            v = verdict_by_bag.get(bag_id)
            route = (route_by_bag or {}).get(bag_id)
            if v == Verdict.CLEAR:
                entry = self.entries.get(bag_id)
                if entry is None or entry.state not in ("released", "releasable"):
                    continue
                if route == Route.BYPASS:
                    groups["bypass_confirmed"].append(bag_id)
                else:
                    # 含 Route.HOPPER（清洁切断）以及路由缺失时的保守归类。
                    groups["hopper_clean_cleared"].append(bag_id)
            elif v == Verdict.AFFECTED:
                groups["affected_held"].append(bag_id)
            elif v == Verdict.UNRESOLVED:
                groups["insufficient_grounds"].append(bag_id)
        groups["unrecovered"] = groups["affected_held"] + groups["insufficient_grounds"]
        groups["notice_id"] = notice_id
        groups["custodian"] = custodian
        return groups

    def mark_returned(self, bag_id: str) -> LedgerEntry:
        """只有实物真正发回后才能调用；未回收状态下无此动作即留痕。"""

        entry = self.entries[bag_id]
        if entry.state not in ("held", "pending_return"):
            raise ValueError(f"袋 {bag_id} 状态 {entry.state}，不存在待发回实物")
        out = LedgerEntry(bag_id, "returned", entry.basis_version, entry.notice_id,
                          "实物已发回并签收")
        self.entries[bag_id] = out
        return out

    @property
    def custodian_sessions(self) -> Tuple[Tuple[str, str], ...]:
        return tuple(self._custodian_sessions)
