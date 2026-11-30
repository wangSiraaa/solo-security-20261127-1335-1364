"""Receiving laboratory: turn a reviewed frame into actual (simulated) use,
or hang it against the books with a stated reason.

The frame-review desk (``frame.review_desk``) produces the *usable ranges* of a
new frame.  The receiving lab does **not** trust that on its own; it separately
checks three local things:

1. the clamp actually present/installed locally,
2. the ranges the work order mandates,
3. the borrowing staff member's credential scope.

Only if all of these line up -- and the frame's qualification **covers every
mandated range on one assembly** -- is a work order released as an actual
simulated-use frame.  Otherwise the order is *hung* (挂账) with a reason.

The high range additionally requires the *installed clamp* to stably hold the
piece in the high range.  Withdrawing only that stability from the installed
clamp is enough to make a double-range order unfulfillable even when the
assembly's own qualification proves both ranges -- the receiving lab's local
clamp state is an independent gate, not something a paper qualification can
override.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .frame import (
    Qualification,
    WorkOrder,
)


# --------------------------------------------------------------------------
# Staff borrowing credential
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class StaffCredential:
    """A worker's entitlement to draw a frame for a set of ranges."""

    staff_id: str
    allowed_ranges: Tuple[str, ...]
    active: bool = True

    def may_use(self, ranges: Sequence[str]) -> bool:
        return self.active and set(ranges) <= set(self.allowed_ranges)

    def as_dict(self) -> dict:
        return {
            "staff_id": self.staff_id,
            "allowed_ranges": list(self.allowed_ranges),
            "active": self.active,
        }


# --------------------------------------------------------------------------
# Acceptance outcome
# --------------------------------------------------------------------------
@dataclass(frozen=True)
class SimulatedUseFrame:
    """A frame the receiving lab has released for actual (simulated) use."""

    order_id: str
    qual_id: str
    assembly_id: str
    ranges: Tuple[str, ...]
    clamp_id: str
    staff_id: str

    def as_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "qual_id": self.qual_id,
            "assembly_id": self.assembly_id,
            "ranges": list(self.ranges),
            "clamp_id": self.clamp_id,
            "staff_id": self.staff_id,
        }


@dataclass(frozen=True)
class Acceptance:
    """Either a released simulated-use frame, or a hang with a reason."""

    order_id: str
    status: str  # "released" | "hung"
    reason: str
    frame: Optional[SimulatedUseFrame] = None
    checks: Dict[str, str] = field(default_factory=dict)

    @property
    def released(self) -> bool:
        return self.status == "released"

    @property
    def hung(self) -> bool:
        return self.status == "hung"

    def as_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "status": self.status,
            "reason": self.reason,
            "frame": self.frame.as_dict() if self.frame else None,
            "checks": dict(self.checks),
        }


class ReceivingLab:
    """The receiving lab's local view: clamps actually on hand and staff rights."""

    def __init__(self) -> None:
        self._clamps: Dict[str, object] = {}
        self._staff: Dict[str, StaffCredential] = {}
        self._acceptances: List[Acceptance] = []

    # setup ----------------------------------------------------------------
    def install_clamp(self, clamp) -> None:
        """Record a clamp as physically installed / on hand locally."""
        self._clamps[clamp.clamp_id] = clamp

    def withdraw_clamp(self, clamp_id: str) -> None:
        self._clamps.pop(clamp_id, None)

    def add_staff(self, cred: StaffCredential) -> None:
        self._staff[cred.staff_id] = cred

    def installed_clamp(self, clamp_id: str):
        return self._clamps.get(clamp_id)

    @property
    def acceptances(self) -> Tuple[Acceptance, ...]:
        return tuple(self._acceptances)

    # the actual gate ------------------------------------------------------
    def receive(
        self,
        order: WorkOrder,
        qual: Optional[Qualification],
        staff_id: str,
        installed_clamp_id: str,
        model: Optional[str] = None,
    ) -> Acceptance:
        """Try to turn ``qual`` into a released frame for ``order``.

        Checks, in order, each recorded with a human-readable note:

        1. the clamp is actually present locally;
        2. a single qualification covers *all* mandated ranges (and model);
        3. if high is mandated, the installed clamp stably holds high;
        4. the staff credential covers all mandated ranges.
        """
        checks: Dict[str, str] = {}
        need = tuple(order.required_ranges)

        clamp = self.installed_clamp(installed_clamp_id)
        if clamp is None:
            checks["clamp_present"] = f"fail: 本地无夹具 {installed_clamp_id}"
            return self._hang(order, "本地夹具不存在，无法装夹", checks)
        checks["clamp_present"] = f"ok: 本地夹具 {installed_clamp_id}"

        if qual is None:
            checks["qualification"] = "fail: 无可用合格证明"
            return self._hang(order, "无覆盖该工作单的合格档", checks)
        if not set(need) <= set(qual.ranges):
            checks["qualification"] = (
                f"fail: 证明仅覆盖 {list(qual.ranges)}，工作单需要 {list(need)}"
            )
            return self._hang(order, "新架合格档不能覆盖该工作单", checks)
        if order.required_model is not None and qual.ring_model != order.required_model:
            checks["model"] = (
                f"fail: 架型号 {qual.ring_model} != 工作单 {order.required_model}"
            )
            return self._hang(order, "型号不符合工作单要求", checks)
        checks["qualification"] = f"ok: {qual.qual_id} 覆盖 {list(need)}"

        if "high" in need:
            if not getattr(clamp, "stably_holds_high", False):
                checks["high_stability"] = (
                    f"fail: 本地夹具 {installed_clamp_id} 高档不自持"
                )
                return self._hang(
                    order,
                    "收货试验室本地夹具高档不自持：即便证明含两档，双档仍不能兑现",
                    checks,
                )
            checks["high_stability"] = f"ok: 本地夹具 {installed_clamp_id} 高档自持"

        cred = self._staff.get(staff_id)
        if cred is None:
            checks["staff"] = f"fail: 无领用记录 {staff_id}"
            return self._hang(order, "工作人员无领用资格记录", checks)
        if not cred.may_use(need):
            checks["staff"] = (
                f"fail: {staff_id} 允许 {list(cred.allowed_ranges)}，"
                f"工作单需要 {list(need)}"
            )
            return self._hang(order, "工作人员领用资格不覆盖所需档位", checks)
        checks["staff"] = f"ok: {staff_id} 允许 {list(cred.allowed_ranges)}"

        frame = SimulatedUseFrame(
            order_id=order.order_id,
            qual_id=qual.qual_id,
            assembly_id=qual.assembly_id,
            ranges=need,
            clamp_id=clamp.clamp_id,
            staff_id=staff_id,
        )
        acc = Acceptance(order.order_id, "released", "实际模拟用架已放行", frame, checks)
        self._acceptances.append(acc)
        return acc

    def _hang(self, order: WorkOrder, reason: str, checks: Dict[str, str]) -> Acceptance:
        acc = Acceptance(order.order_id, "hung", reason, None, checks)
        self._acceptances.append(acc)
        return acc
