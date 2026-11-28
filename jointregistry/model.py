"""Domain model for the offline review/renewal kit.

Field names mirror the narrative:

* unit number, validity range, responsible department, accepted auth kinds
  and covered production lines live on :class:`Profile`;
* a :class:`Receipt` is the simulated-witness acknowledgement that may be
  attached to a profile; ``original`` is the source receipt identifier so a
  receipt copied to two desks stays one witness;
* :class:`LogPeriod` / :class:`LogBook` are the confidential full-validity
  ledgers used by the inspector route;
* :class:`LongCert` / :class:`TempCert` are the registry's own products.
"""

from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Optional

from .intervals import Interval


class Route(str, Enum):
    DUAL_WITNESS = "dual_witness"          # 双见证取交集
    INSPECTOR_LOG = "inspector_log"        # 保密检查员完整台账


class Status(str, Enum):
    ISSUED = "issued"                      # 长证签发
    SUSPENDED = "suspended"                # 挂起（边界模糊等）
    DENIED = "denied"                      # 拒绝（拼接、缺报、无见证等）
    PRACTICE = "practice"                  # 临时证：仅练习检查点
    REISSUED = "reissued"                  # 备机改发
    REALLOCATED = "reallocated"            # 入场端具名递补


@dataclass(frozen=True)
class Profile:
    """Submitted configuration record (the five permitted fields)."""

    unit: str                              # 本单位编号
    validity: Interval                     # 生效区间
    department: str                        # 责任部门
    accepted_kinds: tuple[str, ...]        # 允许的认证种类
    lines: frozenset[str]                  # 覆盖的产线（须与业主目录一致）

    def fingerprint(self) -> str:
        """Identity of 'the same configuration' on a line."""
        return "|".join([
            self.unit,
            str(self.validity.as_pair()),
            self.department,
            ",".join(sorted(self.accepted_kinds)),
            ",".join(sorted(self.lines)),
        ])

    def to_jsonable(self) -> dict:
        return {
            "unit": self.unit,
            "validity": self.validity.as_pair(),
            "department": self.department,
            "accepted_kinds": list(self.accepted_kinds),
            "lines": sorted(self.lines),
        }


@dataclass(frozen=True)
class Receipt:
    """Simulated-witness acknowledgement attached to a profile."""

    receipt_id: str
    point: str                             # 覆盖的产线/机台
    profile: str                           # 所见证的配置单位编号
    covers: Interval                       # 实际见到配置的时段
    department: str                        # 出具回执的责任部门
    original: str                          # 源回执号（同源判定）

    @property
    def source(self) -> str:
        """All copies of one transferred receipt share this source."""
        return self.original or self.receipt_id


@dataclass(frozen=True)
class LogPeriod:
    profile: str                           # "未启用" 表示该换档位置无合规配置
    covers: Interval


@dataclass(frozen=True)
class LogBook:
    """Full non-public synthetic ledger for one point (inspector route)."""

    point: str
    audit_id: str                          # 在案审计号
    periods: tuple[LogPeriod, ...]
    released: bool = False                 # 客户是否允许检查员看整段台账

    def spans_for(self, profile: str) -> list[Interval]:
        return [p.covers for p in self.periods if p.profile == profile]


@dataclass(frozen=True)
class Point:
    """Production-line identifier submitted separately by the line owner."""

    point: str
    owner: str
    capacity: int


@dataclass(frozen=True)
class LongCert:
    serial: str
    point: str
    profile: str
    valid: Interval
    route: Route
    audit_id: Optional[str] = None         # 检查员路线引用的在案审计号
    evidence_ids: tuple[str, ...] = ()     # 双见证路线引用的独立回执号
    supersedes: Optional[str] = None       # 改发时指向原证书/订单

    def covers_slot(self, slot: Interval) -> bool:
        return self.valid.contains(slot)

    def to_jsonable(self) -> dict:
        data = asdict(self)
        data["valid"] = self.valid.as_pair()
        data["route"] = self.route.value
        data["evidence_ids"] = list(self.evidence_ids)
        return {k: v for k, v in data.items() if v not in (None, (), [])}


@dataclass(frozen=True)
class TempCert:
    """Practice-checkpoint-only token: never grants subsequent long access."""

    serial: str
    point: str
    valid: Interval
    purpose: str = "练习检查点"

    def to_jsonable(self) -> dict:
        return {
            "serial": self.serial,
            "point": self.point,
            "valid": self.valid.as_pair(),
            "purpose": self.purpose,
            "long_access": False,
        }


@dataclass(frozen=True)
class RangeProof:
    """What a customer hands over in a later dispute under the log route."""

    point: str
    scope: Interval
    audit_id: str

    def to_jsonable(self) -> dict:
        return {
            "point": self.point,
            "scope": self.scope.as_pair(),
            "audit_id": self.audit_id,
        }


@dataclass(frozen=True)
class ReviewRequest:
    """One point-level order under the customer-selected policy."""

    order_id: str
    point: str
    window: Interval
    route: Route
    evidence_batch: str                    # 批次：禁止拿旧证据永久续发


@dataclass(frozen=True)
class ReviewDecision:
    order_id: str
    point: str
    route: Route
    status: Status
    segment: Interval
    reason: str
    profile: Optional[str] = None
    cert: Optional[LongCert] = None
    range_proof: Optional[RangeProof] = None

    def to_jsonable(self) -> dict:
        return {
            "order_id": self.order_id,
            "point": self.point,
            "route": self.route.value,
            "status": self.status.value,
            "segment": self.segment.as_pair(),
            "reason": self.reason,
            "profile": self.profile,
            "cert": self.cert.to_jsonable() if self.cert else None,
            "range_proof": self.range_proof.to_jsonable() if self.range_proof else None,
        }


@dataclass(frozen=True)
class Task:
    owner: str
    task: str
    range: Interval
    options: tuple[str, ...]
    movable: bool = False


@dataclass(frozen=True)
class Allocation:
    owner: str
    task: str
    point: Optional[str]
    slot: Optional[Interval]
    period: Optional[str]
    cert_serial: Optional[str]
    status: Status
    reason: str

    def to_jsonable(self) -> dict:
        return {
            "owner": self.owner,
            "task": self.task,
            "point": self.point,
            "slot": self.slot.as_pair() if self.slot else None,
            "period": self.period,
            "cert_serial": self.cert_serial,
            "status": self.status.value,
            "reason": self.reason,
        }


@dataclass(frozen=True)
class Substitution:
    """Named substitution result produced at the entrance side."""

    task: str
    from_point: str
    to_point: str
    owner_change: bool
    department_change: bool
    start_change: bool
    slot: Interval
    cert_serial: str
    accepted: bool
    reason: str

    def to_jsonable(self) -> dict:
        data = asdict(self)
        data["slot"] = self.slot.as_pair()
        return data
