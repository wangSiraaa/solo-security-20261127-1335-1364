"""人工协助排班：凭单模式与实时分单模式。

两条路线的共同契约：
- 初始一笔普通请求都必须“真实预约”（占用一个名额或明确登记为
  仅请求记录），并返回欠缺材料清单；
- 人已取用的名额（consumed）与仅留过请求的记录（request log）
  严格分开，后者不得计入上门容量。

凭单模式（VoucherScheduler）：
- 日初由人工席预划限当天、限指定窗口、限名额的凭单；
- 后端掉线仍可凭单预约；
- 凭单名额绑定窗口，工作时段调换后原窗口名额不能提前借给别处。

实时模式（LiveScheduler）：
- 等现场对齐后实时分单，可吸收当天时段更改；
- 只在有确切本人申请时才占名额；
- 后端不在线时不能承诺新的上门，仅登记请求。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .events import AssistanceCase


class OrderKind(str, Enum):
    NORMAL = "normal"          # 普通单
    LANGUAGE = "language"      # 语种支援单（如法语单）


class ReservationState(str, Enum):
    RESERVED = "reserved"            # 已真实预约、占名额
    RECORDED_ONLY = "recorded_only"  # 仅留请求，不占名额
    REJECTED = "rejected"            # 无合规名额，未预约


NORMAL_REQUIRED = ("身份凭证", "现场签到回执", "设备事件任务号")
LANGUAGE_REQUIRED = NORMAL_REQUIRED + ("语种确认单", "翻译窗口确认")


def missing_materials(kind: OrderKind, submitted: set[str]) -> list[str]:
    """按单种计算欠缺材料清单（已交材料不重复列入）。"""

    required = LANGUAGE_REQUIRED if kind == OrderKind.LANGUAGE else NORMAL_REQUIRED
    return [item for item in required if item not in submitted]


@dataclass(frozen=True)
class Window:
    start: int
    end: int

    def contains(self, minute: int) -> bool:
        return self.start <= minute < self.end

    def __str__(self) -> str:
        return f"[{self.start},{self.end})"


@dataclass
class QuotaLedger:
    """按窗口记账的名额台账：预划名额、预约占用、已取用三栏分离。"""

    capacity: dict[Window, int] = field(default_factory=dict)
    _reserved: dict[Window, set[str]] = field(default_factory=dict)
    _consumed: dict[Window, set[str]] = field(default_factory=dict)

    def draw(self, window: Window, seats: int) -> None:
        """日初预划名额（凭单模式）。"""

        self.capacity[window] = self.capacity.get(window, 0) + seats
        self._reserved.setdefault(window, set())
        self._consumed.setdefault(window, set())

    def ensure_window(self, window: Window, seats: int) -> None:
        """实时模式按需登记窗口容量，不预占名额。"""

        if window not in self.capacity:
            self.capacity[window] = seats
            self._reserved[window] = set()
            self._consumed[window] = set()

    def free_seats(self, window: Window) -> int:
        if window not in self.capacity:
            return 0
        return self.capacity[window] - len(self._reserved[window])

    def reserve(self, window: Window, request_id: str) -> bool:
        if window not in self.capacity:
            return False
        # 同一请求在同一窗口只占一个名额：普通单与语种单是同一趟
        # 上门的两个面，重复预约幂等成功，不重复占座。
        if request_id in self._reserved[window]:
            return True
        if self.free_seats(window) <= 0:
            return False
        self._reserved[window].add(request_id)
        return True

    def release(self, window: Window, request_id: str) -> None:
        self._reserved.get(window, set()).discard(request_id)

    def consume(self, window: Window, request_id: str) -> bool:
        """上门真正发生：预约名额转为已取用。"""

        if request_id not in self._reserved.get(window, set()):
            return False
        self._reserved[window].discard(request_id)
        self._consumed[window].add(request_id)
        return True

    def reserved_requests(self, window: Window) -> set[str]:
        return set(self._reserved.get(window, set()))

    def consumed_requests(self, window: Window) -> set[str]:
        return set(self._consumed.get(window, set()))

    def is_consumed(self, request_id: str) -> bool:
        return any(request_id in seats for seats in self._consumed.values())


@dataclass(frozen=True)
class ServiceRequest:
    """进入排班层的一笔已核实请求。"""

    request_id: str
    kind: OrderKind
    window: Window
    language: str | None = None
    submitted_materials: frozenset[str] = frozenset()

    @classmethod
    def from_case(
        cls,
        case: AssistanceCase,
        kind: OrderKind,
        submitted_materials: frozenset[str] = frozenset(),
    ) -> "ServiceRequest":
        assert case.window is not None
        return cls(
            request_id=case.request_id,
            kind=kind,
            window=Window(*case.window),
            language=case.language,
            submitted_materials=submitted_materials,
        )


@dataclass(frozen=True)
class SubmissionResult:
    request_id: str
    receipt_id: str
    mode: str
    state: ReservationState
    window: Window
    kind: OrderKind
    missing: list[str]
    detail: str


class _BaseScheduler:
    mode = "base"
    receipt_prefix = "R"

    def __init__(self, date: str) -> None:
        self.date = date
        self.ledger = QuotaLedger()
        # 仅留过请求的记录（无论是否预约成功都留痕），与名额栏分离。
        self.request_log: dict[str, SubmissionResult] = {}
        self._reservations: dict[str, Window] = {}
        self._seq = 0

    def _next_receipt(self) -> str:
        self._seq += 1
        return f"{self.receipt_prefix}-{self.date}-{self._seq:03d}"

    def reservation_of(self, request_id: str) -> Window | None:
        return self._reservations.get(request_id)

    def request_only_ids(self) -> set[str]:
        return {
            rid
            for rid, result in self.request_log.items()
            if result.state == ReservationState.RECORDED_ONLY
        }

    def consumed_ids(self) -> set[str]:
        """已真实取用名额的请求（不依赖是否还持有预约）。"""
        return {
            rid
            for seats in self.ledger._consumed.values()
            for rid in seats
        }

    def deliver(self, request_id: str) -> bool:
        """上门完成：把预约名额转为已取用。"""

        window = self._reservations.get(request_id)
        if window is None:
            return False
        ok = self.ledger.consume(window, request_id)
        if ok:
            self._reservations.pop(request_id, None)
        return ok

    def _record(
        self,
        req: ServiceRequest,
        state: ReservationState,
        window: Window,
        detail: str,
        receipt_id: str | None = None,
    ) -> SubmissionResult:
        result = SubmissionResult(
            request_id=req.request_id,
            receipt_id=receipt_id or self._next_receipt(),
            mode=self.mode,
            state=state,
            window=window,
            kind=req.kind,
            missing=missing_materials(req.kind, set(req.submitted_materials)),
            detail=detail,
        )
        # 同一请求的后续回执覆盖记录，但已占名额不被冲掉。
        self.request_log[req.request_id] = result
        return result


class VoucherScheduler(_BaseScheduler):
    """凭单模式：日初预划、离线可用、名额绑定窗口不得转借。"""

    mode = "voucher"
    receipt_prefix = "VC"

    def issue_voucher(self, window: Window, seats: int) -> None:
        """人工席日初预划一张限当天/限窗口/限名额的凭单。"""

        self.ledger.draw(window, seats)

    def submit(self, req: ServiceRequest) -> SubmissionResult:
        prior = self.request_log.get(req.request_id)
        if prior is not None and req.request_id in self._reservations:
            return prior  # 幂等：已真实预约不重复占位

        if self.ledger.reserve(req.window, req.request_id):
            self._reservations[req.request_id] = req.window
            return self._record(
                req,
                ReservationState.RESERVED,
                req.window,
                f"凭单预约成功，占用窗口 {req.window} 名额（离线可用）",
            )
        return self._record(
            req,
            ReservationState.REJECTED,
            req.window,
            f"窗口 {req.window} 无预划名额或名额已满，未预约",
        )

    def change_window(self, request_id: str, new_window: Window) -> SubmissionResult:
        """工作时段调换：只在目标窗口本身有空名额时改单，绝不转借。"""

        old_window = self._reservations.get(request_id)
        prior = self.request_log[request_id]
        if old_window is None:
            # 未持有凭单预约（当初就没有预划名额）：无名额可转，
            # 也绝不能借用目标窗口预留给别人的凭单。
            return self._record(
                _proxy(request_id, prior),
                ReservationState.RECORDED_ONLY,
                prior.window,
                "该请求未持有凭单预约，禁止跨窗口转借，保留原请求记录",
                receipt_id=prior.receipt_id,
            )
        if self.ledger.free_seats(new_window) <= 0:
            # 原凭单名额留在原窗口，不能提前借给别处。
            return self._record(
                _proxy(request_id, prior),
                ReservationState.RESERVED,
                old_window,
                (
                    f"目标窗口 {new_window} 无空余预划名额；"
                    f"原窗口 {old_window} 名额保留，禁止跨窗口转借"
                ),
                receipt_id=prior.receipt_id,
            )
        self.ledger.release(old_window, request_id)
        self.ledger.reserve(new_window, request_id)
        self._reservations[request_id] = new_window
        return self._record(
            _proxy(request_id, prior),
            ReservationState.RESERVED,
            new_window,
            f"凭单改窗成功：{old_window} -> {new_window}",
            receipt_id=prior.receipt_id,
        )


class LiveScheduler(_BaseScheduler):
    """实时分单模式：Hub 在线时实时占位，离线只登记不承诺。"""

    mode = "live"
    receipt_prefix = "LV"

    def __init__(self, date: str, hub_online: bool = True) -> None:
        super().__init__(date)
        self.hub_online = hub_online

    def configure_window(self, window: Window, seats: int) -> None:
        self.ledger.ensure_window(window, seats)

    def submit(self, req: ServiceRequest) -> SubmissionResult:
        prior = self.request_log.get(req.request_id)
        if prior is not None and req.request_id in self._reservations:
            return prior

        self.ledger.ensure_window(req.window, seats=0)
        if not self.hub_online:
            # 后端不在线不能承诺新的上门：仅留请求记录，不占名额。
            return self._record(
                req,
                ReservationState.RECORDED_ONLY,
                req.window,
                "Hub 离线：仅登记请求，不承诺新上门，未占名额",
            )

        # 容量为 0 的窗口（未配置班次容量）同样无法承诺。
        if self.ledger.free_seats(req.window) <= 0:
            return self._record(
                req,
                ReservationState.RECORDED_ONLY,
                req.window,
                f"窗口 {req.window} 暂无容量，保留请求记录等待改派",
            )

        self.ledger.reserve(req.window, req.request_id)
        self._reservations[req.request_id] = req.window
        return self._record(
            req,
            ReservationState.RESERVED,
            req.window,
            f"实时分单成功，确切本人申请占用窗口 {req.window} 名额",
        )

    def change_window(self, request_id: str, new_window: Window) -> SubmissionResult:
        """实时模式可吸收当天时段更改，但离线不承诺新时段。"""

        prior = self.request_log[request_id]
        if not self.hub_online:
            return self._record(
                _proxy(request_id, prior),
                prior.state,
                prior.window,
                "Hub 离线：不能承诺新时段，原记录保留",
                receipt_id=prior.receipt_id,
            )
        self.ledger.ensure_window(new_window, seats=0)
        old_window = self._reservations.pop(request_id, None)
        if old_window is not None:
            self.ledger.release(old_window, request_id)
        if self.ledger.free_seats(new_window) <= 0:
            # 新窗口无容量：退回为仅请求记录，等待后续对齐。
            return self._record(
                _proxy(request_id, prior),
                ReservationState.RECORDED_ONLY,
                new_window,
                f"新窗口 {new_window} 无容量，改单降级为仅请求记录",
                receipt_id=prior.receipt_id,
            )
        self.ledger.reserve(new_window, request_id)
        self._reservations[request_id] = new_window
        return self._record(
            _proxy(request_id, prior),
            ReservationState.RESERVED,
            new_window,
            f"实时改窗成功：{old_window} -> {new_window}",
            receipt_id=prior.receipt_id,
        )


def _proxy(request_id: str, prior: SubmissionResult) -> ServiceRequest:
    """改窗时复用原请求要素构造内部入参。"""

    return ServiceRequest(
        request_id=request_id,
        kind=prior.kind,
        window=prior.window,
    )
