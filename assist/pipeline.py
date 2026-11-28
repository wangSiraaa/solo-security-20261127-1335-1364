"""端到端流水线：设备接入 -> 两选一排班 -> 支持队派单。

两条排班路线共用同一套接入与路由，只替换调度器实现，
保证“同一活动两处签到台，客服只派一趟能帮助本人的支持”。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .events import (
    AssistanceCase,
    CaseStatus,
    DeviceOutcome,
    IngestionStatus,
    RawRequest,
)
from .identity import AccountId
from .intake import CompletedHelp, IntakeService
from .routing import OrderState, Router, SupportTeam, WorkOrder
from .scheduling import (
    LiveScheduler,
    OrderKind,
    ServiceRequest,
    SubmissionResult,
    VoucherScheduler,
    Window,
)


@dataclass
class PipelineSummary:
    mode: str
    ingestion: list[tuple[str, str, IngestionStatus, str]]
    cases: list[AssistanceCase]
    orders: list[WorkOrder]
    visits: list[WorkOrder]
    scheduler: object
    shift_usage: dict[tuple[str, int], int]

    def render(self) -> str:
        lines = [f"=== 排班路线：{self.mode} ===", "【接入回执】"]
        for origin, request_id, status, detail in self.ingestion:
            lines.append(f"  {origin:>2} {request_id:<4} {status.value:<16}{detail}")
        lines.append("【工单】")
        for case in self.cases:
            lines.append(
                f"  {case.request_id:<4} {case.status.value:<12}"
                f"来源={sorted(case.origins)} 关闭依据={case.closed_under or '-'}"
            )
        lines.append("【派单】")
        for order in self.orders:
            when = f"{order.team}@{order.shift_minute}" if order.team else order.state.value
            lines.append(
                f"  {order.order_id:<14} {order.kind.value:<9}{when:<12}"
                f"回单={order.receipt_id} 历史={order.history}"
            )
        lines.append(
            f"上门容量占用：{self.shift_usage}；"
            f"实际上门 {len(self.visits)} 趟；"
            f"已取用名额={sorted(self.scheduler.consumed_ids())}；"
            f"仅请求记录={sorted(self.scheduler.request_only_ids())}"
        )
        return "\n".join(lines)


class DispatchPipeline:
    def __init__(
        self,
        intake: IntakeService,
        scheduler: VoucherScheduler | LiveScheduler,
        router: Router,
    ) -> None:
        self.intake = intake
        self.scheduler = scheduler
        self.router = router
        self._submissions: dict[tuple[str, OrderKind], SubmissionResult] = {}

    def run(self, raw_requests: list[RawRequest]) -> PipelineSummary:
        ingestion_log: list[tuple[str, str, IngestionStatus, str]] = []

        # 第一层：对齐来源回执与设备任务号。
        for raw in raw_requests:
            result = self.intake.ingest(raw)
            ingestion_log.append(
                (raw.origin, raw.request_id, result.status, result.detail)
            )
            if result.status not in (
                IngestionStatus.ACCEPTED,
                IngestionStatus.MERGED,
            ):
                continue  # 跨域/无意愿/已关闭/重复者不进入排班

        # 第二层：真实预约（或仅请求记录）+ 欠缺材料清单。
        for case in self.intake.open_cases():
            self._submit_case(case)

        # 第三层：支持队按距离/容量/语种/公示顺序派单。
        orders = self.router.build_orders(self.intake.cases, self._submissions)
        self.router.assign(orders)

        return PipelineSummary(
            mode=self.scheduler.mode,
            ingestion=ingestion_log,
            cases=self.intake.cases,
            orders=orders,
            visits=self.router.assigned_visits(),
            scheduler=self.scheduler,
            shift_usage=self.router.shift_usage(),
        )

    def submit_case(
        self,
        case: AssistanceCase,
        kind: OrderKind,
        materials: frozenset[str] = frozenset(),
    ) -> SubmissionResult:
        """对外暴露的单种提交入口（测试可注入已交材料）。"""

        req = ServiceRequest.from_case(case, kind, materials)
        result = self.scheduler.submit(req)
        self._submissions[(case.request_id, kind)] = result
        return result

    def _submit_case(self, case: AssistanceCase) -> None:
        normal = self.submit_case(case, OrderKind.NORMAL)
        self._submissions[(case.request_id, OrderKind.NORMAL)] = normal
        # 与路由层保持一致：仅非默认语种立语种支援单。
        if case.language and case.language != "zh":
            language = self.submit_case(case, OrderKind.LANGUAGE)
            self._submissions[(case.request_id, OrderKind.LANGUAGE)] = language

    def submission(
        self, request_id: str, kind: OrderKind
    ) -> SubmissionResult | None:
        return self._submissions.get((request_id, kind))


# ---------------------------------------------------------------------
# 样本数据加载
# ---------------------------------------------------------------------


def _load_json(path: Path) -> object:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def build_sample_pipeline(
    base: Path | str,
    mode: str = "voucher",
    hub_online: bool | None = None,
) -> DispatchPipeline:
    """从 auth/ 与 support/ 下的样本 JSON 构建完整流水线。"""

    base = Path(base)
    outcomes_raw = _load_json(base / "auth" / "device_outcomes.json")
    requests_raw = _load_json(base / "auth" / "requests.json")
    services = _load_json(base / "support" / "services.json")
    resources = _load_json(base / "support" / "resources.json")
    cases_raw = _load_json(base / "support" / "cases.json")

    date = "2026-11-28"
    intake = IntakeService(date=date)

    # 设备终态事件：只登记标签，不做识别。
    for event_id, data in outcomes_raw.items():
        intake.register_outcome(
            DeviceOutcome(
                event_id=event_id,
                account=AccountId(data["issuer"], data["account"]),
                label=data["class"],
                success_of_prior_help=data.get("success_of_prior_help"),
            )
        )

    # 已完成人工协助（April-closed 覆盖 M0）。
    for help_id, data in cases_raw.items():
        if "same_day_done_before" in data:
            intake.register_completed_help(
                CompletedHelp(
                    help_id=help_id,
                    person=data["person"],
                    done_minute=data["same_day_done_before"],
                    covers_request=data["covers_request"],
                )
            )

    raw_requests: list[RawRequest] = []
    for data in requests_raw:
        case_meta = cases_raw.get(data["request"], {})
        window = case_meta.get("window")
        raw_requests.append(
            RawRequest(
                request_id=data["request"],
                account=AccountId(data["issuer"], data["account"]),
                person=data["person"],
                origin=data["origin"],
                minute=data["time"],
                want_support=data["want_support"],
                auth_event_id=data["auth_event"],
                language=case_meta.get("language"),
                location=case_meta.get("location"),
                window=tuple(window) if window else None,
                ticket=case_meta.get("ticket"),
            )
        )

    teams = _build_teams(resources)
    router = Router(teams=teams, can_reassign=services["live"]["can_reassign"])

    if mode == "voucher":
        scheduler = _build_voucher_scheduler(
            date, services, cases_raw, resources
        )
    elif mode == "live":
        online = (
            services["live"]["hub_online"] if hub_online is None else hub_online
        )
        scheduler = _build_live_scheduler(
            date, services, cases_raw, online, resources
        )
    else:
        raise ValueError(f"未知排班路线：{mode}")

    return DispatchPipeline(intake, scheduler, router)


def _build_teams(resources: dict) -> list[SupportTeam]:
    teams: list[SupportTeam] = []
    for name, data in resources.items():
        languages = tuple(data["languages"])
        is_language_team = any(lang != "zh" for lang in languages)
        qualifications = ["onsite"]
        serves = [OrderKind.NORMAL]
        if is_language_team:
            qualifications += [f"interpreter:{lang}" for lang in languages]
            serves.append(OrderKind.LANGUAGE)
        teams.append(
            SupportTeam(
                name=name,
                languages=languages,
                base=data["base"],
                travel_rate=data["travel_rate"],
                available_minutes=tuple(data["available"]),
                visit_limit=data["visit_limit"],
                qualifications=tuple(qualifications),
                travel_materials=("local_transport",),
                serves=tuple(serves),
            )
        )
    return teams


def _windows_for(cases_raw: dict) -> dict[str, Window]:
    windows: dict[str, Window] = {}
    for request_id, meta in cases_raw.items():
        if "window" in meta:
            windows[request_id] = Window(*meta["window"])
    return windows


def _build_voucher_scheduler(
    date: str,
    services: dict,
    cases_raw: dict,
    resources: dict,
) -> VoucherScheduler:
    scheduler = VoucherScheduler(date)
    windows = _windows_for(cases_raw)
    # 日初预划：每个保留条目对应一张限窗口、限名额的凭单；
    # 名额取承接组的每班上门上限（assignable 第三位是窗口分钟，不是名额）。
    for request_id, team_name, _minute in services["reserved_windows"]["assignable"]:
        seats = resources[team_name]["visit_limit"]
        scheduler.issue_voucher(windows[request_id], seats)
    return scheduler


def _build_live_scheduler(
    date: str,
    services: dict,
    cases_raw: dict,
    hub_online: bool,
    resources: dict,
) -> LiveScheduler:
    scheduler = LiveScheduler(date, hub_online=hub_online)
    windows = _windows_for(cases_raw)
    # 实时模式容量来自支持队班次上限，不预占名额。
    capacities: dict[Window, int] = {}
    for request_id, team_name, _minute in services["reserved_windows"]["assignable"]:
        window = windows[request_id]
        seats = resources[team_name]["visit_limit"]
        capacities[window] = max(capacities.get(window, 0), seats)
    for window, seats in capacities.items():
        scheduler.configure_window(window, seats)
    return scheduler


def sample_raw_requests(base: Path | str) -> list[RawRequest]:
    """仅加载原始请求（供测试做变体后重新跑流水线）。"""

    base = Path(base)
    requests_raw = _load_json(base / "auth" / "requests.json")
    cases_raw = _load_json(base / "support" / "cases.json")
    result: list[RawRequest] = []
    for data in requests_raw:
        case_meta = cases_raw.get(data["request"], {})
        window = case_meta.get("window")
        result.append(
            RawRequest(
                request_id=data["request"],
                account=AccountId(data["issuer"], data["account"]),
                person=data["person"],
                origin=data["origin"],
                minute=data["time"],
                want_support=data["want_support"],
                auth_event_id=data["auth_event"],
                language=case_meta.get("language"),
                location=case_meta.get("location"),
                window=tuple(window) if window else None,
                ticket=case_meta.get("ticket"),
            )
        )
    return result
