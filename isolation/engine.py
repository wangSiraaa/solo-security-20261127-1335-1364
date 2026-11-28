"""Exact scheduler + independently recomputable feasibility verdicts.

The engine reads *only* from the signed :class:`~isolation.model.Ledger`.
Supplier "compatibility groups" may be passed in but are ignored for the
decision and for any certificate.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from .certificate import CoreWitness, HallWitness
from .model import Ledger, Requirement, Slot


# --------------------------------------------------------------------------- #
# Verdicts
# --------------------------------------------------------------------------- #
@dataclass(frozen=True)
class Infeasible:
    witness: object  # HallWitness | CoreWitness
    reason: str

    @property
    def feasible(self) -> bool:
        return False


@dataclass(frozen=True)
class Feasible:
    allocation: Dict[str, str]  # req_id -> slot_id
    reason: str = "perfect allocation found"

    @property
    def feasible(self) -> bool:
        return True


Verdict = Infeasible | Feasible


# --------------------------------------------------------------------------- #
# Engine
# --------------------------------------------------------------------------- #
class Engine:
    def __init__(self, ledger: Ledger) -> None:
        self.ledger = ledger
        self._slots: List[Slot] = ledger.slots()
        self._slot_by_id: Dict[str, Slot] = {s.slot_id: s for s in self._slots}
        self._changeover: Dict[str, int] = ledger.changeover_map()
        self._reqs: List[Requirement] = ledger.requirements()
        # workstations that have been withdrawn (e.g. suddenly pulled out)
        self.banned_workstations: Set[str] = set()

    def with_withdrawn(self, workstation_ids: Iterable[str]) -> "Engine":
        """Return this engine with the given workstations withdrawn."""
        eng = Engine.__new__(Engine)
        eng.ledger = self.ledger
        eng._slots = self._slots
        eng._slot_by_id = self._slot_by_id
        eng._changeover = self._changeover
        eng._reqs = self._reqs
        eng.banned_workstations = set(self.banned_workstations) | set(workstation_ids)
        return eng

    # -- eligibility ------------------------------------------------------ #
    def eligible_slot_ids(self, req: Requirement) -> List[str]:
        out: List[str] = []
        for s in self._slots:
            if s.workstation_id in self.banned_workstations:
                continue
            if s.day != req.day:
                continue
            if req.vault not in s.allowed_vaults:
                continue
            if (s.end - s.start) < req.duration:
                continue
            out.append(s.slot_id)
        return out

    def _eligible_map(self, req_ids: Iterable[str]) -> Dict[str, List[str]]:
        reqs = {r.req_id: r for r in self._reqs}
        return {rid: self.eligible_slot_ids(reqs[rid]) for rid in req_ids}

    # -- conflict model --------------------------------------------------- #
    def _conflict(self, a: Tuple[Slot, Requirement], b: Tuple[Slot, Requirement]) -> bool:
        sa, _ra = a
        sb, _rb = b
        if sa.slot_id == sb.slot_id:
            return True
        # cabinet can hold only one collectible at a time
        if sa.cabinet_id == sb.cabinet_id:
            if _overlap(sa.start, sa.end, sb.start, sb.end):
                return True
        # workstation needs clearing turnaround between jobs
        if sa.workstation_id == sb.workstation_id:
            co = self._changeover.get(sa.workstation_id, 0)
            if not (sa.end + co <= sb.start or sb.end + co <= sa.start):
                return True
        return False

    # -- exact constrained solve ----------------------------------------- #
    def solve(self, req_ids: Iterable[str] | None = None) -> Optional[Dict[str, str]]:
        """Return a full ``req_id -> slot_id`` allocation or ``None``."""
        ids = list(req_ids) if req_ids is not None else [r.req_id for r in self._reqs]
        reqs = {r.req_id: r for r in self._reqs}
        if any(rid not in reqs for rid in ids):
            return None
        elig = self._eligible_map(ids)
        # MRV: try the most constrained order first
        order = sorted(ids, key=lambda r: (len(elig[r]), r))
        assignment: Dict[str, str] = {}
        chosen: Dict[str, Slot] = {}

        def backtrack(i: int) -> bool:
            if i == len(order):
                return True
            rid = order[i]
            for sid in sorted(elig[rid]):
                slot = self._slot_by_id[sid]
                if sid in chosen.values():
                    continue
                if any(self._conflict((slot, reqs[rid]), (chosen[o], reqs[o])) for o in assignment):
                    continue
                assignment[rid] = sid
                chosen[rid] = slot
                if backtrack(i + 1):
                    return True
                del assignment[rid]
                del chosen[rid]
            return False

        return dict(assignment) if backtrack(0) else None

    # -- Hall violator extraction ---------------------------------------- #
    def _hall_violator(self, req_ids: Sequence[str]) -> Optional[FrozenSet[str]]:
        """Find ``S`` with ``|N(S)| < |S|`` in the eligibility graph, if any."""
        elig = self._eligible_map(req_ids)
        left = list(req_ids)
        # maximum bipartite matching (Kuhn's algorithm) on eligibility only
        match_slot: Dict[str, str] = {}  # slot -> req
        match_req: Dict[str, str] = {}   # req -> slot

        def try_augment(r: str, seen: Set[str]) -> bool:
            for s in elig[r]:
                if s in seen:
                    continue
                seen.add(s)
                if s not in match_slot or try_augment(match_slot[s], seen):
                    match_slot[s] = r
                    match_req[r] = s
                    return True
            return False

        for r in left:
            try_augment(r, set())

        unmatched = [r for r in left if r not in match_req]
        if not unmatched:
            return None  # perfect eligibility matching exists

        # S = left vertices reachable from unmatched via alternating paths
        # (left -> right along non-matching, right -> left along matching)
        reachable_left: Set[str] = set(unmatched)
        q: deque[str] = deque(unmatched)
        while q:
            r = q.popleft()
            for s in elig[r]:
                if match_req.get(r) == s:
                    continue
                owner = match_slot.get(s)
                if owner is not None and owner not in reachable_left:
                    reachable_left.add(owner)
                    q.append(owner)
        # standard Hall lemma; confirm with the witness's own recomputation
        cand = frozenset(reachable_left)
        ok, _ = HallWitness(cand).verify(self.ledger)
        if ok:
            return cand
        # defensive fallback: brute force smallest-|S| violator
        return self._brute_hall(left, elig)

    def _brute_hall(
        self, left: Sequence[str], elig: Mapping[str, Sequence[str]]
    ) -> Optional[FrozenSet[str]]:
        from itertools import combinations

        n = len(left)
        for size in range(1, n + 1):
            for combo in combinations(left, size):
                union: Set[str] = set()
                for r in combo:
                    union.update(elig[r])
                if len(union) < size:
                    return frozenset(combo)
        return None

    # -- minimal infeasible core ----------------------------------------- #
    def _minimal_core(self, req_ids: Sequence[str]) -> Optional[FrozenSet[str]]:
        core = list(req_ids)
        # first drop to an infeasible subset (all of req_ids is assumed infeasible)
        changed = True
        while changed:
            changed = False
            for rid in list(core):
                trial = [r for r in core if r != rid]
                if trial and self.solve(trial) is None:
                    core = trial
                    changed = True
                    break
        # now shave to inclusion-minimal: removing any single member is feasible
        for rid in list(core):
            trial = [r for r in core if r != rid]
            if trial and self.solve(trial) is None:
                core = trial
        return frozenset(core) if core else None

    # -- decision --------------------------------------------------------- #
    def decide(
        self,
        req_ids: Iterable[str] | None = None,
        *,
        supplier_groups: Optional[Mapping[str, object]] = None,
    ) -> Verdict:
        """Decide feasibility using only signed records.

        ``supplier_groups`` is accepted for API compatibility with the outsourced
        scheduler but is deliberately ignored for the decision and certificate.
        """
        del supplier_groups  # never trusted
        ids = list(req_ids) if req_ids is not None else [r.req_id for r in self._reqs]
        for rid in ids:
            if not self.ledger.has_requirement(rid):
                raise KeyError(f"unknown requirement {rid!r}")

        alloc = self.solve(ids)
        if alloc is not None:
            return Feasible(alloc)

        # Prefer a Hall witness (purely eligibility-based, strongest).
        hall = self._hall_violator(ids)
        if hall is not None:
            return Infeasible(
                HallWitness(hall),
                "two orders each schedulable alone cannot both be taken",
            )
        core = self._minimal_core(ids)
        if core is not None:
            return Infeasible(
                CoreWitness(core),
                "concrete cabinet / clearing conflicts make the set impossible",
            )
        # single requirement that is itself unschedulable
        if len(ids) == 1:
            return Infeasible(
                HallWitness(frozenset(ids)),
                "the order has no eligible service window",
            )
        raise AssertionError("infeasible but no witness found")  # pragma: no cover

    # -- allocation re-verification after a shift change ------------------ #
    def verify_allocation(self, allocation: Mapping[str, str]) -> Tuple[bool, List[str]]:
        """Recompute every constraint on an allocation against signed records."""
        issues: List[str] = []
        reqs = {r.req_id: r for r in self._reqs}
        used_slots: Dict[str, str] = {}
        chosen: Dict[str, Slot] = {}
        for rid, sid in allocation.items():
            if rid not in reqs:
                issues.append(f"allocation cites unknown requirement {rid!r}")
                continue
            if sid not in self._slot_by_id:
                issues.append(f"allocation cites unknown slot {sid!r}")
                continue
            req = reqs[rid]
            slot = self._slot_by_id[sid]
            if sid in used_slots:
                issues.append(f"slot {sid!r} assigned to both {used_slots[sid]!r} and {rid!r}")
                continue
            used_slots[sid] = rid
            if slot.day != req.day:
                issues.append(f"{rid!r}: slot {sid!r} is on day {slot.day}, demand on day {req.day}")
            if req.vault not in slot.allowed_vaults:
                issues.append(
                    f"{rid!r}: vault {req.vault!r} not allowed by slot {sid!r} "
                    f"({sorted(slot.allowed_vaults)})"
                )
            if (slot.end - slot.start) < req.duration:
                issues.append(f"{rid!r}: slot {sid!r} too short for duration {req.duration}")
            chosen[rid] = slot
        rids = list(chosen)
        for i in range(len(rids)):
            for j in range(i + 1, len(rids)):
                a, b = rids[i], rids[j]
                if self._conflict((chosen[a], reqs[a]), (chosen[b], reqs[b])):
                    issues.append(_conflict_text(a, chosen[a], b, chosen[b], self._changeover))
        return (not issues), issues


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _overlap(a0: int, a1: int, b0: int, b1: int) -> bool:
    return a0 < b1 and b0 < a1


def _conflict_text(a: str, sa: Slot, b: str, sb: Slot, co: Mapping[str, int]) -> str:
    if sa.cabinet_id == sb.cabinet_id and _overlap(sa.start, sa.end, sb.start, sb.end):
        return (
            f"{a!r} and {b!r} share cabinet {sa.cabinet_id!r} over overlapping time "
            f"[{sa.start},{sa.end}) vs [{sb.start},{sb.end})"
        )
    need = co.get(sa.workstation_id, 0)
    return (
        f"{a!r} and {b!r} on workstation {sa.workstation_id!r} need {need} units "
        f"of clearing time between [{sa.start},{sa.end}) and [{sb.start},{sb.end})"
    )
