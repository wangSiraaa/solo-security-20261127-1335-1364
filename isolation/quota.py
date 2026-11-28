"""Incremental quotas, augmenting matches, and withdrawal-impact analysis.

Story mapping:

* the institution signs a **served quota per sealing batch** (封存批号) — it
  keeps the right to decide who is served, releasing capacity batch by batch;
* the outsourced scheduler may only supply an inspectable **augmenting or
  exchange process** (a sequence of matching flips) to fit one more order into
  the already-signed quotas;
* when a workstation is **withdrawn**, identify which existing rights (already
  assigned orders) are affected — i.e. which orders lose *all* eligible service
  windows.

Everything is recomputed from signed records; the quota itself is a signed
institution record, not a supplier suggestion.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Dict, FrozenSet, List, Mapping, Optional, Sequence, Set, Tuple

from .engine import Engine
from .model import Ledger
from .signing import Key, sign_payload, verify_record


class QuotaError(Exception):
    pass


# --------------------------------------------------------------------------- #
# Signed quota records
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Quota:
    quota_id: str
    batch_no: str
    day: int
    max_served: int

    def to_payload(self) -> Dict[str, object]:
        return {
            "kind": "quota",
            "quota_id": self.quota_id,
            "batch_no": self.batch_no,
            "day": self.day,
            "max_served": self.max_served,
        }


def sign_quota(quota: Quota, key: Key) -> Dict[str, object]:
    return sign_payload(quota.to_payload(), key)


def parse_quota(envelope: Mapping[str, object], ledger: Ledger) -> Quota:
    payload = verify_record(envelope, ledger.ring)
    if payload.get("kind") != "quota":
        raise QuotaError("not a quota record")
    try:
        q = Quota(
            quota_id=str(payload["quota_id"]),
            batch_no=str(payload["batch_no"]),
            day=int(payload["day"]),
            max_served=int(payload["max_served"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise QuotaError(f"malformed quota: {exc}") from exc
    if q.max_served < 0:
        raise QuotaError("quota must be non-negative")
    return q


# --------------------------------------------------------------------------- #
# Augmenting / exchange process
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Flip:
    """One step of an augmenting/exchange process: move ``req`` onto ``slot``."""

    req_id: str
    slot_id: str
    displaced_req: Optional[str] = None  # the order previously holding this slot


def augmenting_process(
    ledger: Ledger,
    new_req: str,
    current: Mapping[str, str],
) -> Optional[List[Flip]]:
    """Find an inspectable augmenting path to place ``new_req``.

    Returns the ordered list of flips (each recomputable by the institution), or
    ``None`` if no augmenting/exchange path exists.

    The search only enforces *slot injectivity* (one order per slot).  Concrete
    cabinet/workstation/clearing constraints are checked separately by
    ``Engine.verify_allocation`` — this process is a proposal, not a decision.
    """
    if new_req in current:
        return []
    engine = Engine(ledger)
    owner: Dict[str, str] = {sid: rid for rid, sid in current.items()}
    req = ledger.requirement(new_req)

    # direct free slot: single flip
    for sid in engine.eligible_slot_ids(req):
        if sid not in owner:
            return [Flip(new_req, sid)]

    # BFS over occupied slots.  parent[slot] = (req that wants it, slot that
    # req currently occupies or None if it is the new order).
    parent: Dict[str, Tuple[str, Optional[str]]] = {}
    visited: Set[str] = set()
    queue: deque[str] = deque()
    for sid in engine.eligible_slot_ids(req):
        if sid in visited:
            continue
        visited.add(sid)
        parent[sid] = (new_req, None)
        queue.append(sid)

    while queue:
        sid = queue.popleft()
        holder = owner[sid]
        hreq = ledger.requirement(holder)
        for alt in engine.eligible_slot_ids(hreq):
            if alt == sid:
                continue
            if alt not in owner:
                # augmenting path ends here: holder -> alt (free), then unwind
                flips = [Flip(holder, alt)]
                cur: Optional[str] = sid
                while cur is not None:
                    req_wanting, prev = parent[cur]
                    flips.append(Flip(req_wanting, cur, displaced_req=owner.get(cur)))
                    cur = prev
                flips.reverse()
                return flips
            if alt not in visited:
                visited.add(alt)
                parent[alt] = (holder, sid)  # holder (on sid) wants alt
                queue.append(alt)
    return None


def apply_process(current: Mapping[str, str], flips: Sequence[Flip]) -> Dict[str, str]:
    """Apply a flip sequence to an allocation (pure bookkeeping)."""
    alloc: Dict[str, str] = dict(current)
    for f in flips:
        # remove whoever currently sits on the target slot
        for rid, sid in list(alloc.items()):
            if sid == f.slot_id and rid != f.req_id:
                del alloc[rid]
                break
        alloc[f.req_id] = f.slot_id
    return alloc


# --------------------------------------------------------------------------- #
# Batch quotas
# --------------------------------------------------------------------------- #
def quota_respects(
    ledger: Ledger,
    allocation: Mapping[str, str],
    quotas: Mapping[str, Quota],
) -> Tuple[bool, List[str]]:
    """Check each batch's served count against its signed quota."""
    issues: List[str] = []
    counts: Dict[Tuple[str, int], int] = {}
    for rid in allocation:
        req = ledger.requirement(rid)
        counts[(req.batch_no, req.day)] = counts.get((req.batch_no, req.day), 0) + 1
    for (batch, day), n in counts.items():
        q = quotas.get(batch)
        if q is None:
            continue
        if q.day != day:
            issues.append(f"quota for batch {batch!r} is for day {q.day}, allocation on day {day}")
        if n > q.max_served:
            issues.append(
                f"batch {batch!r} serves {n} orders but signed quota is {q.max_served}"
            )
    return (not issues), issues


# --------------------------------------------------------------------------- #
# Workstation withdrawal impact
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class WithdrawalImpact:
    withdrawn: FrozenSet[str]
    affected: Dict[str, str]  # req_id -> human-readable reason

    @property
    def has_impact(self) -> bool:
        return bool(self.affected)


def withdrawal_impact(
    ledger: Ledger,
    allocation: Mapping[str, str],
    withdrawn_workstations: Sequence[str],
) -> WithdrawalImpact:
    """Identify which allocated orders are affected by withdrawing workstations.

    An order is affected if, with the workstations withdrawn, it has **no
    eligible service window** (its right can no longer be honoured), or if its
    current slot sits on a withdrawn workstation and no alternative exists.
    """
    withdrawn = frozenset(withdrawn_workstations)
    eng = Engine(ledger)
    eng_w = eng.with_withdrawn(withdrawn)
    affected: Dict[str, str] = {}
    for rid in allocation:
        if not ledger.has_requirement(rid):
            continue
        req = ledger.requirement(rid)
        remaining = eng_w.eligible_slot_ids(req)
        if not remaining:
            affected[rid] = "no eligible service window remains on any surviving workstation"
    return WithdrawalImpact(withdrawn=withdrawn, affected=affected)


def revalidate_after_withdrawal(
    ledger: Ledger,
    allocation: Mapping[str, str],
    withdrawn_workstations: Sequence[str],
) -> Tuple[bool, Dict[str, str], List[str]]:
    """After withdrawal: is the *surviving* set still fully assignable?

    Returns ``(all_ok, reassignment, issues)``.  ``reassignment`` is a fresh
    feasible allocation for every order that still has service windows.
    """
    impact = withdrawal_impact(ledger, allocation, withdrawn_workstations)
    if impact.has_impact:
        return False, {}, [f"{rid}: {why}" for rid, why in impact.affected.items()]
    eng = Engine(ledger).with_withdrawn(withdrawn_workstations)
    alloc = eng.solve([rid for rid in allocation if ledger.has_requirement(rid)])
    if alloc is None:
        return False, {}, ["surviving orders cannot all be reassigned after withdrawal"]
    return True, alloc, []
