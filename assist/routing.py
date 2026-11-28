"""支持队路由：核实工单 -> 班次派单。

输入只有三类已核实材料：真实的人（接入层 OPEN 工单）、最近一次
未办请求与站点（location/window）。派单约束：

- 距离：|站点位置 - 队驻地| × 路程费率，优先最近的合格队；
- 每班容量：每个班次（队 × 出发时刻）上门次数不超过 visit_limit；
- 翻译语种：语种支援单只能由持有对应口译资格且班次落在窗口内的
  队承接；普通单始终签单，等容量；
- 站点公示顺序：按接入立单顺序（sequence）先进先接；
- 换语种必须“可实际改派”（有合格队且有班次余量），否则拒改；
- 未派回单可用于客户改约到新的合规时间。

J2 是 M1 的迟到副本（接入层已并单），这里一个工单只建一次、只
占一次上门容量；M0 在接入层已关闭，本层根本不会看到。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .events import AssistanceCase, CaseStatus
from .scheduling import OrderKind, SubmissionResult, Window


class OrderState(str, Enum):
    SIGNED = "signed"          # 已签单（工单成立、持回单），尚未派班
    ASSIGNED = "assigned"      # 已派到具体队的具体班次
    UNASSIGNED = "unassigned"  # 无合规班次，回单保留可改约
    REJECTED = "rejected"


@dataclass(frozen=True)
class SupportTeam:
    """支持队：语言、资格、路程材料与每班上门上限。"""

    name: str
    languages: tuple[str, ...]
    base: int
    travel_rate: int
    available_minutes: tuple[int, ...]
    visit_limit: int
    qualifications: tuple[str, ...] = ()
    travel_materials: tuple[str, ...] = ()
    serves: tuple[OrderKind, ...] = (OrderKind.NORMAL,)

    def distance_to(self, location: int) -> int:
        return abs(location - self.base) * self.travel_rate

    def qualified_for(self, kind: OrderKind, language: str | None) -> bool:
        if kind not in self.serves:
            return False
        if kind == OrderKind.LANGUAGE:
            return f"interpreter:{language}" in self.qualifications
        # 普通单由默认语种（zh）现场队承接；法语队的班次因此不会被
        # 普通单占用，留给持有真实法语申请的人。
        return "onsite" in self.qualifications and "zh" in self.languages


@dataclass
class WorkOrder:
    order_id: str
    request_id: str
    person: str
    language: str | None
    location: int
    window: Window
    kind: OrderKind
    state: OrderState
    sequence: int
    receipt_id: str
    team: str | None = None
    shift_minute: int | None = None
    distance: int | None = None
    history: list[str] = field(default_factory=list)

    @property
    def unassigned(self) -> bool:
        return self.state in (OrderState.SIGNED, OrderState.UNASSIGNED)


@dataclass
class Router:
    teams: list[SupportTeam]
    can_reassign: bool = True
    # (队名, 出发时刻) -> 已用上门次数
    _shift_usage: dict[tuple[str, int], int] = field(default_factory=dict)
    _orders: dict[str, WorkOrder] = field(default_factory=dict)

    # ---- 建单 -------------------------------------------------------

    def build_orders(
        self,
        cases: list[AssistanceCase],
        submissions: dict[tuple[str, OrderKind], SubmissionResult],
    ) -> list[WorkOrder]:
        """只消费已核实的 OPEN 工单；每站按公示顺序（sequence）接件。"""

        orders: list[WorkOrder] = []
        for case in sorted(cases, key=lambda c: (c.sequence, c.request_id)):
            if case.status != CaseStatus.OPEN:
                continue  # M0 等已关闭工单绝不进入路由
            assert case.window is not None
            window = Window(*case.window)
            kinds = [OrderKind.NORMAL]
            # 仅非默认语种才立语种支援单（zh 普通对话不占翻译资源）。
            if case.language and case.language != "zh":
                kinds.append(OrderKind.LANGUAGE)
            for kind in kinds:
                submission = submissions.get((case.request_id, kind))
                if submission is None:
                    continue  # 未真实提交的单种不建单（名额留给真实申请人）
                order = WorkOrder(
                    order_id=f"{case.request_id}:{kind.value}",
                    request_id=case.request_id,
                    person=case.person,
                    language=case.language,
                    location=case.location or 0,
                    window=window,
                    kind=kind,
                    state=OrderState.SIGNED,
                    sequence=case.sequence,
                    receipt_id=submission.receipt_id,
                )
                self._orders[order.order_id] = order
                orders.append(order)
        return orders

    # ---- 派单 -------------------------------------------------------

    def assign(self, orders: list[WorkOrder]) -> list[WorkOrder]:
        """按公示顺序逐单派班，返回全部工单（含未派成者）。"""

        for order in sorted(orders, key=lambda o: (o.sequence, o.kind.value)):
            self._assign_one(order)
        return orders

    def _assign_one(self, order: WorkOrder) -> WorkOrder:
        candidates: list[tuple[int, int, SupportTeam, int]] = []
        for team in self.teams:
            if not team.qualified_for(order.kind, order.language):
                continue
            for minute in team.available_minutes:
                # 语种支援单的班次必须落在承诺窗口内；普通单不限时段。
                if order.kind == OrderKind.LANGUAGE and not order.window.contains(minute):
                    continue
                if self._shift_usage.get((team.name, minute), 0) >= team.visit_limit:
                    continue
                candidates.append(
                    (team.distance_to(order.location), team.base, team, minute)
                )
        if not candidates:
            # 普通单始终签单等容量；语种单窗口外保留为未协助，凭回单改约。
            order.state = (
                OrderState.SIGNED
                if order.kind == OrderKind.NORMAL
                else OrderState.UNASSIGNED
            )
            order.history.append(
                "普通单签单待班"
                if order.kind == OrderKind.NORMAL
                else f"无落在窗口 {order.window} 内的合格{order.language}班次，保留未协助"
            )
            return order

        _, _, team, minute = min(candidates, key=lambda c: (c[0], c[1]))
        self._shift_usage[(team.name, minute)] = (
            self._shift_usage.get((team.name, minute), 0) + 1
        )
        order.team = team.name
        order.shift_minute = minute
        order.distance = team.distance_to(order.location)
        order.state = OrderState.ASSIGNED
        order.history.append(
            f"派 {team.name} {minute} 分出发，路程 {order.distance}"
        )
        return order

    # ---- 语种改派 ---------------------------------------------------

    def reassign_language(
        self, order: WorkOrder, new_language: str
    ) -> WorkOrder:
        """换语种：必须能实际改派到有资格、有余量的队，否则原样退回。"""

        if not self.can_reassign:
            order.history.append("当前服务不允许改派，语种变更被拒绝")
            return order
        if order.kind != OrderKind.LANGUAGE:
            order.history.append("仅语种支援单可改派语种")
            return order

        previous_team = order.team
        previous_minute = order.shift_minute
        if previous_team and previous_minute is not None:
            self._shift_usage[(previous_team, previous_minute)] -= 1

        probe = WorkOrder(
            order_id=order.order_id,
            request_id=order.request_id,
            person=order.person,
            language=new_language,
            location=order.location,
            window=order.window,
            kind=OrderKind.LANGUAGE,
            state=OrderState.SIGNED,
            sequence=order.sequence,
            receipt_id=order.receipt_id,
        )
        result = self._assign_one(probe)
        if result.state != OrderState.ASSIGNED:
            # 改派不成立：恢复原班次占用，工单保持原样。
            order.history.append(
                f"改派 {new_language} 无合格余量班次，拒绝变更，维持原派单"
            )
            if previous_team and previous_minute is not None:
                self._shift_usage[(previous_team, previous_minute)] += 1
            return order

        order.language = new_language
        order.team = result.team
        order.shift_minute = result.shift_minute
        order.distance = result.distance
        order.state = OrderState.ASSIGNED
        order.history.append(
            f"语种实际改派：{previous_team} -> {result.team}（{new_language}）"
        )
        return order

    # ---- 凭回单改约 -------------------------------------------------

    def reschedule(
        self,
        order: WorkOrder,
        new_window: Window,
        scheduler,
    ) -> WorkOrder:
        """客户凭未派回单改约到新的合规时间，并立即重新派班。"""

        if order.state == OrderState.ASSIGNED:
            order.history.append("已派工单不能凭未派回单改约")
            return order
        old_receipt = order.receipt_id
        change = scheduler.change_window(order.request_id, new_window)
        order.window = new_window
        # 改约换发新回单，未派旧回单留痕，便于按回执对账。
        new_receipt = f"{change.receipt_id}/R2"
        order.receipt_id = new_receipt
        self._assign_one(order)
        order.history.append(
            f"凭旧回单 {old_receipt} 改约至 {new_window}，"
            f"换发 {new_receipt}：{order.state.value}"
        )
        return order

    # ---- 查询 -------------------------------------------------------

    def assigned_visits(self) -> list[WorkOrder]:
        return [
            order
            for order in self._orders.values()
            if order.state == OrderState.ASSIGNED
        ]

    def shift_usage(self) -> dict[tuple[str, int], int]:
        return dict(self._shift_usage)
