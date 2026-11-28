"""Entrance-side scheduler.

The entrance desk holds the equipment production plan plus two disjoint
access periods (R and S) and movable task slots.  It only gives a slot to a
cooperating party when a *real* identity-compliance long certificate covers
that slot: practice tokens never qualify.  Hand-off up/downstream happens
through machine-readable issuance/dispatch manifests.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Optional

from .intervals import Interval
from .model import Allocation, LongCert, Status, Substitution, Task
from .registry import Registry


class Scheduler:
    def __init__(self, registry: Registry,
                 periods: Optional[dict[str, Interval]] = None):
        self.registry = registry
        self.periods = periods or {
            "R": Interval(3, 6),   # 接入期一：两个接入期互不共享
            "S": Interval(6, 8),   # 接入期二
        }
        # Hard rule: the two access periods must not share any slot.
        ordered = sorted(self.periods.values(), key=lambda iv: iv.start)
        for earlier, later in zip(ordered, ordered[1:]):
            if earlier.end > later.start:
                raise ValueError("access periods must be disjoint")
        self.allocations: list[Allocation] = []
        self.substitutions: list[Substitution] = []
        self._busy: dict[tuple[str, int], str] = {}

    def period_of(self, window: Interval) -> Optional[str]:
        for name, period in self.periods.items():
            if period.contains(window):
                return name
        return None

    def _eligible_cert(self, point: str, window: Interval) -> Optional[LongCert]:
        return self.registry.cert_covers(point, window)

    def dispatch(self, task: Task) -> Allocation:
        period = self.period_of(task.range)
        if period is None:
            alloc = self._fail(task, None, "OUTSIDE_PERIOD: 窗口不落在任一接入期内")
            self.allocations.append(alloc)
            return alloc
        for point in task.options:
            if not self.registry.store.known_point(point):
                continue
            cert = self._eligible_cert(point, task.range)
            if cert is None:
                continue  # no real long cert: temp practice tokens don't count
            if any(self._busy.get((point, t)) for t in task.range.slots()):
                continue
            for t in task.range.slots():
                self._busy[(point, t)] = task.task
            alloc = Allocation(
                owner=task.owner, task=task.task, point=point,
                slot=task.range, period=period, cert_serial=cert.serial,
                status=Status.ISSUED,
                reason=f"ALLOCATED: {period} 期内由长证 {cert.serial} 覆盖",
            )
            self.allocations.append(alloc)
            return alloc
        alloc = self._fail(
            task, period,
            "NO_QUALIFIED_WINDOW: 候选项均无覆盖该窗口的真实身份合规长证",
        )
        self.allocations.append(alloc)
        return alloc

    @staticmethod
    def _fail(task: Task, period: Optional[str], reason: str) -> Allocation:
        return Allocation(
            owner=task.owner, task=task.task, point=None, slot=None,
            period=period, cert_serial=None, status=Status.DENIED, reason=reason,
        )

    # ---- movable slots: named substitution ----------------------------

    def move_task(self, task: Task, from_point: str, to_point: str,
                  new_window: Interval) -> Substitution:
        """Accept a substitution only when device, department and start
        slot all change, and the target has covering cert for the new period.
        """
        old_owner = self.registry.store.owner_of(from_point)
        new_owner = self.registry.store.owner_of(to_point)
        device_change = from_point != to_point
        department_change = (
            old_owner is not None and new_owner is not None and old_owner != new_owner
        )
        start_change = task.range.start != new_window.start
        period = self.period_of(new_window)

        cert = self._eligible_cert(to_point, new_window) if period else None
        checks = {
            "device": device_change,
            "department": department_change,
            "start_slot": start_change,
            "target_period": period is not None,
            "target_cert": cert is not None,
        }
        accepted = all(checks.values())
        if accepted:
            reason = f"SUBSTITUTION_ACCEPTED: 设备/责任部门/开工时段三项均变更，{period} 期长证覆盖"
            for t in new_window.slots():
                self._busy[(to_point, t)] = task.task
        else:
            failed = [k for k, ok in checks.items() if not ok]
            reason = "SUBSTITUTION_REJECTED: 未通过项 " + ",".join(failed)

        sub = Substitution(
            task=task.task, from_point=from_point, to_point=to_point,
            owner_change=department_change, department_change=department_change,
            start_change=start_change, slot=new_window,
            cert_serial=cert.serial if cert else "",
            accepted=accepted, reason=reason,
        )
        self.substitutions.append(sub)
        return sub

    # ---- hand-off manifest --------------------------------------------

    def dispatch_manifest(self) -> dict:
        return {
            "schema": "joint-registry/dispatch-manifest/v1",
            "periods": {name: iv.as_pair() for name, iv in self.periods.items()},
            "periods_disjoint": True,
            "allocations": [a.to_jsonable() for a in self.allocations],
            "substitutions": [s.to_jsonable() for s in self.substitutions],
        }

    def write_manifest(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.dispatch_manifest(), ensure_ascii=False, indent=2)
        )


def load_tasks(work_plans_path: str | Path) -> tuple[list[Task], list[int]]:
    body = json.loads(Path(work_plans_path).read_text())
    movable = set(body.get("later_only", []))
    tasks: list[Task] = []
    for raw in body["proposed"]:
        tasks.append(Task(
            owner=raw["owner"],
            task=raw["task"],
            range=Interval(*raw["range"]),
            options=tuple(raw["options"]),
            movable=any(t in movable for t in range(*raw["range"])),
        ))
    raw = body["route_distinguishing"]
    exclusive = Task(
        owner=raw["owner"], task=raw["task"],
        range=Interval(*raw["range"]), options=tuple(raw["options"]),
    )
    return tasks, exclusive
