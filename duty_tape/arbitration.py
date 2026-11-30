"""Private arbitration desk: assign named complaints to review seats.

The desk holds a second, *private* data set (never shown to applicants):

* the candidate reviewers and their per-day capacity (当天可办件数);
* recusal relations with people who handled a post (与经手人的回避关系).

A reviewer must recuse from any case they personally handled; the self rule is
implicit, additional relations are supplied explicitly.  Each case is an
indivisible "整件" and is placed with one review seat.

Planning policy (as specified):

1. maximise the number of cases that can be served;
2. on ties, prefer earlier filing order (立案顺序) -- which case to pull first.

Opening a *named* case consumes one of the assigned reviewer's daily slots.
Re-opening the original case is idempotent: it does not consume a second slot.

The public receipt returned to an applicant deliberately omits the recusal
relations, the handling people, and the alternatives considered.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence, Set, Tuple


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class Reviewer:
    person_id: str
    name: str = ""
    capacity: int = 1

    @classmethod
    def from_mapping(cls, obj: Mapping[str, Any]) -> "Reviewer":
        pid = str(obj.get("person_id") or obj.get("reviewer_id") or obj.get("id") or "").strip()
        if not pid:
            raise ValueError("reviewer entry without person_id")
        cap = obj.get("daily_capacity", obj.get("capacity", 1))
        return cls(
            person_id=pid,
            name=str(obj.get("name", "")),
            capacity=int(cap),
        )


@dataclass(frozen=True)
class Case:
    case_id: str
    filed_at: str = ""
    post_id: str = ""
    start: str = ""
    end: Optional[str] = None
    handlers: Tuple[str, ...] = ()

    @classmethod
    def from_mapping(cls, obj: Mapping[str, Any]) -> "Case":
        cid = str(obj.get("case_id") or obj.get("id") or "").strip()
        if not cid:
            raise ValueError("case entry without case_id")
        handlers = obj.get("handlers") or ()
        if isinstance(handlers, str):
            handlers = [handlers]
        return cls(
            case_id=cid,
            filed_at=str(obj.get("filed_at", "")),
            post_id=str(obj.get("post_id", "")),
            start=str(obj.get("start", "")),
            end=(None if obj.get("end") in (None, "") else str(obj.get("end"))),
            handlers=tuple(str(h) for h in handlers),
        )

    def with_handlers(self, handlers: Iterable[str]) -> "Case":
        return Case(
            case_id=self.case_id,
            filed_at=self.filed_at,
            post_id=self.post_id,
            start=self.start,
            end=self.end,
            handlers=tuple(handlers),
        )


class ArbitrationError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Min-cost max-flow (tiny, dependency-free)                                  #
# --------------------------------------------------------------------------- #


class _MCMF:
    def __init__(self, n: int) -> None:
        self.n = n
        self.graph: List[List[List[int]]] = [[] for _ in range(n)]  # edges: [to, cap, cost, rev]

    def add_edge(self, u: int, v: int, cap: int, cost: int) -> None:
        self.graph[u].append([v, cap, cost, len(self.graph[v])])
        self.graph[v].append([u, 0, -cost, len(self.graph[u]) - 1])

    def min_cost_flow(self, s: int, t: int) -> Tuple[int, int]:
        flow = 0
        cost = 0
        n = self.n
        INF = float("inf")
        while True:
            dist = [INF] * n
            in_queue = [False] * n
            prevv = [-1] * n
            preve = [-1] * n
            dist[s] = 0
            # SPFA for shortest path with possible negative residual edges.
            from collections import deque

            dq = deque([s])
            in_queue[s] = True
            while dq:
                u = dq.popleft()
                in_queue[u] = False
                for i, e in enumerate(self.graph[u]):
                    v, cap, ecost, _rev = e
                    if cap > 0 and dist[u] + ecost < dist[v]:
                        dist[v] = dist[u] + ecost
                        prevv[v] = u
                        preve[v] = i
                        if not in_queue[v]:
                            dq.append(v)
                            in_queue[v] = True
            if dist[t] == INF:
                break
            # augment by 1 (unit capacities at the source->case edges)
            d = 1
            v = t
            while v != s:
                u = prevv[v]
                e = preve[v]
                d = min(d, self.graph[u][e][1])
                v = u
            v = t
            while v != s:
                u = prevv[v]
                e = preve[v]
                self.graph[u][e][1] -= d
                self.graph[v][self.graph[u][e][3]][1] += d
                v = u
            flow += d
            cost += d * dist[t]
        return flow, cost


@dataclass
class Plan:
    assignments: Dict[str, str] = field(default_factory=dict)  # case_id -> reviewer_id
    opened: Dict[str, str] = field(default_factory=dict)  # already-opened case -> reviewer
    sealed: Dict[str, str] = field(default_factory=dict)  # case_id -> reason
    reviewers: List[Dict[str, Any]] = field(default_factory=list)

    @property
    def served(self) -> int:
        return len(self.assignments)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "assignments": dict(self.assignments),
            "opened": dict(self.opened),
            "sealed": dict(self.sealed),
            "reviewers": list(self.reviewers),
            "served": self.served,
        }


class ArbitrationDesk:
    """Candidate reviewers + capacities + recusals + opening ledger."""

    def __init__(
        self,
        reviewers: Sequence[Reviewer],
        recusals: Iterable[Tuple[str, str]] = (),
        *,
        ledger_path: str | os.PathLike[str] | None = None,
        clock=None,
    ) -> None:
        self.reviewers = list(reviewers)
        self._by_id = {r.person_id: r for r in self.reviewers}
        self.recusals: Set[Tuple[str, str]] = {
            (a, b) for a, b in recusals
        }
        self.recusals |= {(r.person_id, r.person_id) for r in self.reviewers}
        self.ledger_path = Path(ledger_path) if ledger_path else None
        self.clock = clock or _utc_now

    # ----------------------------------------------------------- constructors

    @classmethod
    def from_private(
        cls,
        data: Mapping[str, Any],
        *,
        ledger_path: str | os.PathLike[str] | None = None,
        clock=None,
    ) -> "ArbitrationDesk":
        reviewers = [Reviewer.from_mapping(r) for r in data.get("reviewers", [])]
        recusals: List[Tuple[str, str]] = []
        for item in data.get("recusals", []):
            if isinstance(item, (list, tuple)) and len(item) == 2:
                recusals.append((str(item[0]), str(item[1])))
            elif isinstance(item, Mapping):
                r = str(item.get("reviewer") or item.get("reviewer_id") or "")
                p = str(item.get("person") or item.get("handler") or item.get("person_id") or "")
                if r and p:
                    recusals.append((r, p))
        return cls(reviewers, recusals, ledger_path=ledger_path, clock=clock)

    # ---------------------------------------------------------------- ledger

    def _load_ledger(self) -> List[Dict[str, Any]]:
        if not self.ledger_path or not self.ledger_path.exists():
            return []
        events: List[Dict[str, Any]] = []
        with self.ledger_path.open("r", encoding="utf-8") as f:
            for line in f:
                if line.strip():
                    events.append(json.loads(line))
        return events

    def _append_ledger(self, event: Dict[str, Any]) -> None:
        if not self.ledger_path:
            self._memory_ledger().append(event)
            return
        self.ledger_path.parent.mkdir(parents=True, exist_ok=True)
        with self.ledger_path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
            f.flush()
            os.fsync(f.fileno())

    def _memory_ledger(self) -> List[Dict[str, Any]]:
        if not hasattr(self, "_mem"):
            self._mem: List[Dict[str, Any]] = []
        return self._mem

    def ledger(self) -> List[Dict[str, Any]]:
        if not self.ledger_path:
            return list(self._memory_ledger())
        return self._load_ledger()

    def opened(self) -> Dict[str, str]:
        out: Dict[str, str] = {}
        for event in self.ledger():
            if event.get("event") == "case_opened":
                out[event["case_id"]] = event["reviewer"]
        return out

    def opens_by(self, reviewer_id: str) -> int:
        return sum(1 for r in self.opened().values() if r == reviewer_id)

    def remaining(self, reviewer_id: str) -> int:
        rev = self._by_id.get(reviewer_id)
        if rev is None:
            return 0
        return max(0, rev.capacity - self.opens_by(reviewer_id))

    # --------------------------------------------------------------- recusal

    def is_recused(self, reviewer_id: str, handlers: Iterable[str]) -> bool:
        recused = {p for (r, p) in self.recusals if r == reviewer_id}
        return any(h in recused for h in handlers)

    def eligible_reviewers(self, case: Case) -> List[str]:
        return [
            r.person_id
            for r in self.reviewers
            if not self.is_recused(r.person_id, case.handlers)
        ]

    # ----------------------------------------------------------------- plan

    def plan(self, cases: Sequence[Case]) -> Plan:
        opened = self.opened()
        remaining = {r.person_id: self.remaining(r.person_id) for r in self.reviewers}

        plan = Plan(opened=dict(opened))
        filing_order = sorted(
            (c for c in cases if c.case_id not in opened),
            key=lambda c: (c.filed_at or "", c.case_id),
        )
        unopened = filing_order

        # Eligibility (recusal only) per unopened case.
        eligible: Dict[str, List[str]] = {
            c.case_id: self.eligible_reviewers(c) for c in unopened
        }

        # Build the matching graph.  The flow first maximises the *number* of
        # cases served (each source->case edge carries one unit; the algorithm
        # augments until no augmenting path remains).  Among all maximum
        # matchings we want the lexicographically-earliest set of filed cases,
        # so earlier cases get an exponentially larger weight.  ``BASE`` >
        # number of cases guarantees no carry between digit positions, making
        # the score a true lexicographic indicator vector.  We minimise the
        # negative score, i.e. maximise it.
        reviewer_ids = [r.person_id for r in self.reviewers]
        r_index = {rid: i for i, rid in enumerate(reviewer_ids)}
        n_cases = len(unopened)
        base_weight = n_cases + 1
        c_index = {c.case_id: i for i, c in enumerate(unopened)}
        base_rev = 1 + n_cases
        sink = base_rev + len(reviewer_ids)
        src = 0
        mcmf = _MCMF(sink + 1)

        for rank, case in enumerate(unopened):
            node = 1 + c_index[case.case_id]
            weight = -(base_weight ** (n_cases - 1 - rank))
            mcmf.add_edge(src, node, 1, weight)
            for rid in eligible[case.case_id]:
                mcmf.add_edge(node, base_rev + r_index[rid], 1, 0)
        for rid in reviewer_ids:
            cap = remaining.get(rid, 0)
            if cap > 0:
                mcmf.add_edge(base_rev + r_index[rid], sink, cap, 0)

        mcmf.min_cost_flow(src, sink)

        # Read back chosen edges.
        for rank, case in enumerate(unopened):
            node = 1 + c_index[case.case_id]
            chosen = None
            for e in mcmf.graph[node]:
                v, cap, _cost, _rev = e
                if base_rev <= v < sink and cap == 0:
                    # Original cap was 1 and it was used.
                    chosen = reviewer_ids[v - base_rev]
                    break
            if chosen is not None:
                plan.assignments[case.case_id] = chosen
                remaining[chosen] -= 1

        # Explain the still-unserved cases.
        for case in unopened:
            if case.case_id in plan.assignments:
                continue
            elig = eligible[case.case_id]
            if not elig:
                reason = "all candidate reviewers are recused for this case"
            elif all(remaining.get(rid, 0) <= 0 for rid in elig):
                reason = "no eligible reviewer has remaining daily capacity"
            else:
                reason = "capacity reserved for earlier-filed cases"
            plan.sealed[case.case_id] = reason

        plan.reviewers = [
            {
                "person_id": r.person_id,
                "name": r.name,
                "capacity": r.capacity,
                "opened": self.opens_by(r.person_id),
                "remaining": remaining.get(r.person_id, 0),
            }
            for r in self.reviewers
        ]
        return plan

    # ----------------------------------------------------------------- open

    def open(
        self,
        case: Case,
        cases: Sequence[Case],
        *,
        reviewer: str | None = None,
    ) -> Dict[str, Any]:
        """Open one named case, consuming a slot exactly once.

        ``case`` must be present in ``cases`` (the full filing sequence) so the
        planner can honour earlier-filed priorities.
        """
        opened = self.opened()
        if case.case_id in opened:
            return {
                "case_id": case.case_id,
                "status": "already_open",
                "reviewer": opened[case.case_id],
                "slot_consumed": False,
                "filed_at": case.filed_at,
                "handlers": list(case.handlers),
                "eligible_reviewers": self.eligible_reviewers(case),
            }

        plan = self.plan(cases)
        assigned = plan.assignments.get(case.case_id)

        if reviewer is not None:
            eligible = self.eligible_reviewers(case)
            if reviewer not in self._by_id:
                raise ArbitrationError(f"unknown reviewer {reviewer!r}")
            if self.is_recused(reviewer, case.handlers):
                raise ArbitrationError(f"reviewer {reviewer!r} must recuse this case")
            if self.remaining(reviewer) <= 0:
                raise ArbitrationError(f"reviewer {reviewer!r} has no remaining capacity")
            assigned = reviewer

        if assigned is None:
            return {
                "case_id": case.case_id,
                "status": "sealed",
                "reviewer": None,
                "slot_consumed": False,
                "filed_at": case.filed_at,
                "handlers": list(case.handlers),
                "eligible_reviewers": self.eligible_reviewers(case),
                "sealed_reason": plan.sealed.get(case.case_id, "no eligible reviewer"),
            }

        event = {
            "event": "case_opened",
            "case_id": case.case_id,
            "reviewer": assigned,
            "filed_at": case.filed_at,
            "time": self.clock(),
            "handlers": list(case.handlers),
        }
        self._append_ledger(event)
        return {
            "case_id": case.case_id,
            "status": "opened",
            "reviewer": assigned,
            "slot_consumed": True,
            "filed_at": case.filed_at,
            "handlers": list(case.handlers),
            "eligible_reviewers": self.eligible_reviewers(case),
        }

    # -------------------------------------------------------- public receipt

    @staticmethod
    def public_receipt(result: Mapping[str, Any]) -> Dict[str, Any]:
        """Applicant-facing reply: no recusal relations, no handler identities."""
        status = result.get("status")
        receipt: Dict[str, Any] = {
            "case_id": result.get("case_id"),
            "status": status,
            "filed_at": result.get("filed_at"),
        }
        if status in ("opened", "already_open"):
            receipt["review_seat"] = result.get("reviewer")
            receipt["message"] = (
                "complaint accepted; assigned to a review seat for handling"
                if status == "opened"
                else "complaint was already opened; no additional slot required"
            )
        else:
            receipt["review_seat"] = None
            receipt["message"] = "complaint remains sealed; no seat available today"
        # Explicitly excluded: handlers, eligible_reviewers, sealed_reason,
        # recusal relations.
        return receipt
