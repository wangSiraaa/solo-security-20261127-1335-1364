"""设备事件、原始协助请求与接入工单的领域模型。

人脸复查等动作是虚构认证器已经拍板的“终态标签”，本系统只接收设备
核好的事件并登记标签，绝不运行任何识别算法。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum

from .identity import AccountId


class TerminalLabel(str, Enum):
    """虚构认证器可能给出的终态标签（仅登记，不做判定）。"""

    FACE_REVIEW_PENDING = "face_review_pending"  # 人脸复查待办
    VERIFIABLE = "verifiable"                    # 设备核定可核验
    DEVICE_REJECTED = "device_rejected"          # 设备终态拒绝


class IngestionStatus(str, Enum):
    """一次来源回执接入的处置结果。"""

    ACCEPTED = "accepted"                # 立为待办工单
    MERGED = "merged"                    # 同账户同日协助，并入既有工单
    DUPLICATE = "duplicate"              # 迟到副本，只处理一次
    FOREIGN_DOMAIN = "foreign_domain"    # 另域发行事件，拒绝
    NO_WILLINGNESS = "no_willingness"    # 本人未表达协助意愿
    UNKNOWN_EVENT = "unknown_event"      # 设备事件未登记
    CLOSED = "closed"                    # 已办人工协助覆盖，不再重排


class CaseStatus(str, Enum):
    OPEN = "open"
    CLOSED = "closed"              # 已办协助覆盖（如 M0）
    REJECTED = "rejected"          # 跨域等不合规情形
    RECORDED_ONLY = "recorded_only"


@dataclass(frozen=True)
class DeviceOutcome:
    """设备已核定的终态事件。

    success_of_prior_help 非空时，表示该事件所印证的是早前一笔已完成
    的人工协助；设备之后补报的旧失败不得据此重新派车。
    """

    event_id: str
    account: AccountId
    label: str
    success_of_prior_help: str | None = None
    device_verified: bool = True


@dataclass(frozen=True)
class RawRequest:
    """现场来源（签到台/登录渠道）上报的一条协助回执。"""

    request_id: str
    account: AccountId
    person: str
    origin: str                       # 来源设备/渠道，如 J、J2、W
    minute: int                       # 回执时间（当日分钟）
    want_support: bool                # 本人协助意愿
    auth_event_id: str                # 对齐的设备任务号（设备事件）
    language: str | None = None
    location: int | None = None
    window: tuple[int, int] | None = None
    ticket: str | None = None


@dataclass
class AssistanceCase:
    """核实通过后的人工协助工单。"""

    request_id: str
    account: AccountId
    person: str
    auth_event_id: str
    origins: set[str]
    latest_minute: int
    want_support: bool
    status: CaseStatus
    sequence: int
    language: str | None = None
    location: int | None = None
    window: tuple[int, int] | None = None
    ticket: str | None = None
    closed_under: str | None = None
    merged_requests: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
