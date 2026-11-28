"""Two mutually isolated transfer routes + work-order audit.

Story mapping:

* two isolation orders are moved along **two mutually isolated routes**
  (no shared cabinet at any time, no shared workstation without clearing);
* each route is a ``Leg`` chain with **exactly one cabinet-to-cabinet relay**;
* workstations have a **clearing turnaround** (``changeover``) between jobs;
* a **stale work order** whose two "segments" secretly reuse the same cabinet
  must be caught (``validate_work_order``) while the legitimate order still
  delivers (``validate_plan``).

All checks are recomputed from signed records; a plan is just a proposed
assignment and carries no authority of its own.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Mapping, Optional, Tuple

from .engine import Engine
from .model import Ledger, Requirement, Slot
from .signing import Key, SignatureError, sign_payload, verify_record


class RouteError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Institution clearing receipts ("馆内清空回执")
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class ClearingReceipt:
    """A signed statement that a workstation is not available before ``cleared_at``.

    Postponing this receipt (a later ``cleared_at``) can invalidate a transfer
    leg that was previously fine, which may force the route's cabinet-to-cabinet
    relay to be redone.
    """

    receipt_id: str
    workstation_id: str
    day: int
    cleared_at: int

    def to_payload(self) -> Dict[str, object]:
        return {
            "kind": "clearing_receipt",
            "receipt_id": self.receipt_id,
            "workstation_id": self.workstation_id,
            "day": self.day,
            "cleared_at": self.cleared_at,
        }


def sign_clearing_receipt(receipt: ClearingReceipt, key: Key) -> Dict[str, object]:
    return sign_payload(receipt.to_payload(), key)


def parse_clearing_receipt(envelope: Mapping[str, object], ledger: Ledger) -> ClearingReceipt:
    payload = verify_record(envelope, ledger.ring)
    if payload.get("kind") != "clearing_receipt":
        raise SignatureError("not a clearing receipt")
    try:
        r = ClearingReceipt(
            receipt_id=str(payload["receipt_id"]),
            workstation_id=str(payload["workstation_id"]),
            day=int(payload["day"]),
            cleared_at=int(payload["cleared_at"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise SignatureError(f"malformed clearing receipt: {exc}") from exc
    if r.cleared_at < 0:
        raise SignatureError("cleared_at must be non-negative")
    return r


class ClearingBook:
    """Verified clearing receipts, keyed by ``(workstation_id, day)``."""

    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self._by_key: Dict[Tuple[str, int], ClearingReceipt] = {}

    def add(self, envelope: Mapping[str, object]) -> ClearingReceipt:
        r = parse_clearing_receipt(envelope, self.ledger)
        self._by_key[(r.workstation_id, r.day)] = r
        return r

    def cleared_at(self, workstation_id: str, day: int) -> int:
        r = self._by_key.get((workstation_id, day))
        return r.cleared_at if r else 0

    def snapshot(self) -> Dict[Tuple[str, int], int]:
        return {k: r.cleared_at for k, r in self._by_key.items()}



@dataclass(frozen=True)
class Leg:
    """One segment of a route: a slot actually used for the move."""

    slot_id: str
    cabinet_id: str
    workstation_id: str
    start: int
    end: int


@dataclass(frozen=True)
class Route:
    """A single order's transfer: a sequence of legs on one business day.

    ``relay_index`` is the leg boundary where the collectible changes cabinet
    (the "cabinet-to-cabinet relay").  Exactly one relay is required.
    """

    req_id: str
    legs: Tuple[Leg, ...]
    relay_index: int  # boundary between legs[relay_index-1] and legs[relay_index]

    def cabinets(self) -> List[str]:
        return [leg.cabinet_id for leg in self.legs]


@dataclass(frozen=True)
class Plan:
    routes: Tuple[Route, ...]
    day: int


# --------------------------------------------------------------------------- #
# Planning two isolated routes
# --------------------------------------------------------------------------- #
def plan_two_isolated_routes(
    ledger: Ledger,
    req_a: str,
    req_b: str,
    *,
    day: int | None = None,
    clearing: Optional[ClearingBook] = None,
) -> Plan:
    """Plan two independently isolated one-relay routes for two orders.

    Raises ``RouteError`` if no such pair of routes exists under signed
    commitments, clearing turnarounds, and the single-relay rule.
    """
    engine = Engine(ledger)
    reqs = {r.req_id: r for r in [ledger.requirement(req_a), ledger.requirement(req_b)]}
    if req_a == req_b:
        raise RouteError("two isolated routes require two distinct orders")
    d = day if day is not None else reqs[req_a].day
    if reqs[req_a].day != reqs[req_b].day:
        raise RouteError("both orders must be on the same business day for a paired transfer")
    if d != reqs[req_a].day:
        raise RouteError("requested day does not match the signed demands")

    co = ledger.changeover_map()
    slots = [s for s in ledger.slots() if s.day == d]
    by_id = {s.slot_id: s for s in slots}

    def eligible(req: Requirement) -> List[Slot]:
        return [s for s in slots if req.vault in s.allowed_vaults and (s.end - s.start) >= req.duration]

    elig_a = sorted(eligible(reqs[req_a]), key=lambda s: (s.start, s.end, s.slot_id))
    elig_b = sorted(eligible(reqs[req_b]), key=lambda s: (s.start, s.end, s.slot_id))

    # Try to build each route as a two-leg chain (one relay).  A single-slot leg
    # is a degenerate route only if its cabinet would not be a "relay"; but the
    # exercise requires exactly one relay, so each route needs 2 legs in
    # different cabinets, ordered in time with a workstation clearing gap.
    for s1 in elig_a:
        for s2 in elig_a:
            if s1.slot_id == s2.slot_id or s1.cabinet_id == s2.cabinet_id:
                continue
            route_a = _make_route(reqs[req_a], s1, s2, co)
            if route_a is None:
                continue
            for t1 in elig_b:
                for t2 in elig_b:
                    if t1.slot_id == t2.slot_id or t1.cabinet_id == t2.cabinet_id:
                        continue
                    route_b = _make_route(reqs[req_b], t1, t2, co)
                    if route_b is None:
                        continue
                    plan = Plan((route_a, route_b), d)
                    if validate_plan(ledger, plan, clearing=clearing)[0]:
                        return plan
    raise RouteError("no pair of isolated one-relay routes exists under signed records")


def _make_route(req: Requirement, s1: Slot, s2: Slot, co: Mapping[str, int]) -> Route | None:
    """Order two slots into a chain with exactly one relay, honouring clearing."""
    # two possible time orders
    for first, second in ((s1, s2), (s2, s1)):
        if first.end > second.start:
            continue  # must be sequential in time for a relay
        # clearing turnaround applies if the same workstation continues
        if first.workstation_id == second.workstation_id:
            need = co.get(first.workstation_id, 0)
            if first.end + need > second.start:
                continue
        legs = (
            Leg(first.slot_id, first.cabinet_id, first.workstation_id, first.start, first.end),
            Leg(second.slot_id, second.cabinet_id, second.workstation_id, second.start, second.end),
        )
        return Route(req_id=req.req_id, legs=legs, relay_index=1)
    return None


# --------------------------------------------------------------------------- #
# Validation
# --------------------------------------------------------------------------- #
def _overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def validate_plan(
    ledger: Ledger,
    plan: Plan,
    *,
    clearing: Optional[ClearingBook] = None,
) -> Tuple[bool, List[str]]:
    """Recompute every constraint of a two-route plan from signed records.

    If ``clearing`` is given, every leg must start at or after that
    workstation's signed clearing receipt for the day (a postponed receipt can
    therefore invalidate a previously fine leg).
    """
    issues: List[str] = []
    by_id: Dict[str, Slot] = {s.slot_id: s for s in ledger.slots()}
    co = ledger.changeover_map()

    if len(plan.routes) != 2:
        issues.append(f"plan must contain exactly 2 routes, got {len(plan.routes)}")
    seen_reqs = set()
    all_legs: List[Tuple[str, Leg]] = []

    for route in plan.routes:
        if route.req_id in seen_reqs:
            issues.append(f"order {route.req_id!r} appears in more than one route")
        seen_reqs.add(route.req_id)
        if not ledger.has_requirement(route.req_id):
            issues.append(f"route cites unknown order {route.req_id!r}")
            continue
        req = ledger.requirement(route.req_id)
        if req.day != plan.day:
            issues.append(f"route {route.req_id!r} day {req.day} != plan day {plan.day}")
        # exactly one cabinet-to-cabinet relay
        cabinets = route.cabinets()
        changes = sum(1 for x, y in zip(cabinets, cabinets[1:]) if x != y)
        if not (1 <= route.relay_index <= len(route.legs) - 1):
            issues.append(f"route {route.req_id!r}: relay_index {route.relay_index} out of range")
        if changes != 1:
            issues.append(
                f"route {route.req_id!r}: expected exactly one cabinet relay, found {changes}"
            )
        # legs must be sequentially feasible with clearing turnaround
        for i, leg in enumerate(route.legs):
            slot = by_id.get(leg.slot_id)
            if slot is None:
                issues.append(f"route {route.req_id!r}: unknown slot {leg.slot_id!r}")
                continue
            if (slot.cabinet_id, slot.workstation_id, slot.start, slot.end) != (
                leg.cabinet_id, leg.workstation_id, leg.start, leg.end
            ):
                issues.append(
                    f"route {route.req_id!r}: leg {leg.slot_id!r} disagrees with signed slot"
                )
            if req.vault not in slot.allowed_vaults:
                issues.append(
                    f"route {route.req_id!r}: vault {req.vault!r} not allowed on {leg.slot_id!r}"
                )
            if (slot.end - slot.start) < req.duration:
                issues.append(f"route {route.req_id!r}: leg {leg.slot_id!r} too short")
            if clearing is not None:
                cleared = clearing.cleared_at(leg.workstation_id, plan.day)
                if leg.start < cleared:
                    issues.append(
                        f"route {route.req_id!r}: leg {leg.slot_id!r} starts {leg.start} "
                        f"before workstation {leg.workstation_id!r} clearing receipt "
                        f"({cleared})"
                    )
            if i > 0:
                prev = route.legs[i - 1]
                if prev.end > leg.start:
                    issues.append(
                        f"route {route.req_id!r}: legs out of order "
                        f"({prev.slot_id!r} ends {prev.end} after {leg.slot_id!r} starts {leg.start})"
                    )
                if prev.workstation_id == leg.workstation_id:
                    need = co.get(leg.workstation_id, 0)
                    if prev.end + need > leg.start:
                        issues.append(
                            f"route {route.req_id!r}: insufficient clearing ({need}) "
                            f"on workstation {leg.workstation_id!r}"
                        )
            all_legs.append((route.req_id, leg))

    # mutual isolation: no two legs from *different* routes may share a cabinet
    # during overlap, nor a workstation without clearing.
    for i in range(len(all_legs)):
        for j in range(i + 1, len(all_legs)):
            (ra, la) = all_legs[i]
            (rb, lb) = all_legs[j]
            if ra == rb:
                continue
            if la.cabinet_id == lb.cabinet_id and _overlap(la.start, la.end, lb.start, lb.end):
                issues.append(
                    f"routes {ra!r}/{rb!r} share cabinet {la.cabinet_id!r} "
                    f"over overlapping time"
                )
            if la.workstation_id == lb.workstation_id and _overlap(la.start, la.end, lb.start, lb.end):
                issues.append(
                    f"routes {ra!r}/{rb!r} share workstation {la.workstation_id!r} "
                    f"simultaneously"
                )
    return (not issues), issues


# --------------------------------------------------------------------------- #
# Stale work-order audit
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class WorkOrder:
    """A supplied work order with named cabinet/interval segments.

    A stale one may *look* fully scheduled while quietly reusing one cabinet for
    two of its segments.
    """

    order_id: str
    segments: Tuple[Leg, ...]


def validate_work_order(
    ledger: Ledger,
    plan: Plan,
    work_order: WorkOrder,
) -> Tuple[bool, List[str]]:
    """Audit a supplier work order against a *legitimately valid* plan.

    A work order is acceptable only if:
      * each of its segments matches a signed slot for the same order, and
      * all its segments are internally cabinet-disjoint in overlapping time, and
      * it refers to an order actually present in the (valid) plan.

    The stale order that "shares one cabinet across two segments" fails; the
    legitimate order still passes and remains deliverable.
    """
    issues: List[str] = []
    by_id = {s.slot_id: s for s in ledger.slots()}
    plan_reqs = {r.req_id for r in plan.routes}

    if work_order.order_id not in plan_reqs:
        issues.append(f"work order cites order {work_order.order_id!r} not in the valid plan")
        return False, issues

    for seg in work_order.segments:
        slot = by_id.get(seg.slot_id)
        if slot is None:
            issues.append(f"work order segment cites unknown slot {seg.slot_id!r}")
            continue
        if (slot.cabinet_id, slot.workstation_id, slot.start, slot.end) != (
            seg.cabinet_id, seg.workstation_id, seg.start, seg.end
        ):
            issues.append(f"work order segment {seg.slot_id!r} disagrees with signed slot")

    # internal cabinet reuse across two segments in overlapping time = stale fraud
    for i in range(len(work_order.segments)):
        for j in range(i + 1, len(work_order.segments)):
            a = work_order.segments[i]
            b = work_order.segments[j]
            if a.cabinet_id == b.cabinet_id:
                if a.slot_id == b.slot_id or _overlap(a.start, a.end, b.start, b.end):
                    issues.append(
                        f"stale work order {work_order.order_id!r}: two segments "
                        f"({a.slot_id!r}, {b.slot_id!r}) reuse cabinet {a.cabinet_id!r}"
                    )
    return (not issues), issues


def deliver(
    ledger: Ledger,
    plan: Plan,
    work_order: WorkOrder,
    *,
    clearing: Optional[ClearingBook] = None,
) -> Tuple[bool, str]:
    """Attempt delivery for one work order; the valid plan's other route survives.

    Returns ``(delivered, message)``.  A stale work order is refused *without*
    invalidating the plan, so the legitimate other order can still be delivered.
    """
    plan_ok, plan_issues = validate_plan(ledger, plan, clearing=clearing)
    if not plan_ok:
        return False, "plan itself is invalid: " + "; ".join(plan_issues)
    wo_ok, wo_issues = validate_work_order(ledger, plan, work_order)
    if not wo_ok:
        return False, "work order refused: " + "; ".join(wo_issues)
    return True, f"order {work_order.order_id!r} delivered on its isolated route"


def redeliver_after_receipt(
    ledger: Ledger,
    plan: Plan,
    clearing: ClearingBook,
) -> Tuple[Optional[Plan], List[str]]:
    """After a clearing receipt is postponed, redo the relay if it is now invalid.

    Returns ``(new_plan, issues)``.  If the original plan still validates it is
    returned unchanged; otherwise a fresh isolated plan is built, or ``None`` is
    returned with the reasons the verified allocation must be redone.
    """
    ok, issues = validate_plan(ledger, plan, clearing=clearing)
    if ok:
        return plan, []
    reqs = [r.req_id for r in plan.routes]
    if len(reqs) != 2:
        return None, issues + ["cannot rebuild a plan that is not a two-route plan"]
    try:
        new_plan = plan_two_isolated_routes(ledger, reqs[0], reqs[1], day=plan.day, clearing=clearing)
    except RouteError as exc:
        return None, issues + [f"relay cannot be redone: {exc}"]
    return new_plan, issues
