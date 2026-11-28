"""本地账户认证异常接管与人工协助排班领域包。

分层：
- identity/events: 账户身份（发行域内有效）与设备终态事件；
- intake: 设备事件接入、来源回执对齐、去重、跨域拒绝、已办协助防重排；
- scheduling: 凭单模式 / 实时模式两条排班路线与名额台账；
- routing: 支持队按距离、班容量、语种与站点公示顺序派单、改派、改约；
- pipeline: 把三层串成一次端到端的“只派一趟”流程。
"""

from .identity import AccountId
from .events import (
    DeviceOutcome,
    RawRequest,
    AssistanceCase,
    CaseStatus,
    IngestionStatus,
    TerminalLabel,
)
from .intake import IntakeService, CompletedHelp, IngestionResult
from .scheduling import (
    OrderKind,
    QuotaLedger,
    VoucherScheduler,
    LiveScheduler,
    ServiceRequest,
    SubmissionResult,
    missing_materials,
)
from .routing import Router, SupportTeam, WorkOrder, OrderState
from .pipeline import DispatchPipeline, PipelineSummary

__all__ = [
    "AccountId",
    "DeviceOutcome",
    "RawRequest",
    "AssistanceCase",
    "CaseStatus",
    "IngestionStatus",
    "TerminalLabel",
    "IntakeService",
    "CompletedHelp",
    "IngestionResult",
    "OrderKind",
    "QuotaLedger",
    "VoucherScheduler",
    "LiveScheduler",
    "ServiceRequest",
    "SubmissionResult",
    "missing_materials",
    "Router",
    "SupportTeam",
    "WorkOrder",
    "OrderState",
    "DispatchPipeline",
    "PipelineSummary",
]
