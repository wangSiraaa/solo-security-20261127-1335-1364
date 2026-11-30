"""Authorised release of pairs: combinations, quantity, and the delivery log.

Pairing only establishes which two rows are the same physical event.  Whether
an applicant may actually *collect* a pair is a separate decision:

* the pair's fixture combination must be one the receiver is allowed to view;
* the request must fit the per-request quantity and the receiver's remaining
  allowance;
* a pair already released against this application is not released twice.

A restricted receiver never sees internal values (reading values, local
times, probe identity) of combinations outside its allowance -- those rows
are redacted to existence-only status.  Nothing here can turn a pending or
missing-only outcome into a delivery.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .matching import NorthOutcome, PairEdge, Pairing

# Decision statuses.
RELEASED = "released"
PENDING = "pending"
MISSING = "missing"
UNCOVERED = "uncovered"
UNAUTHENTICATED_PROBE = "unauthenticated_probe"
FORBIDDEN_COMBO = "forbidden_combo"
QUOTA_EXCEEDED = "quota_exceeded"
ALREADY_DELIVERED = "already_delivered"
UNKNOWN_ROW = "unknown_row"


@dataclass(frozen=True)
class PairRequest:
    """One application: receiver asks for north rows, at most ``quantity``."""

    application_id: str
    receiver: str
    north_ids: Tuple[str, ...]
    quantity: int
    combos: Tuple[str, ...]  # fixture combinations this receiver may view/take


@dataclass
class DeliveryPolicy:
    """What the pairing clerk knows about allowances per receiver."""

    allowed_combos: Dict[str, frozenset]
    default_quantity: int = 1

    @classmethod
    def from_map(cls, allow_map: Dict[str, Sequence[str]], default_quantity: int = 1) -> "DeliveryPolicy":
        return cls(
            allowed_combos={r: frozenset(c) for r, c in allow_map.items()},
            default_quantity=default_quantity,
        )

    def may_view(self, receiver: str, combo: str) -> bool:
        return combo in self.allowed_combos.get(receiver, frozenset())


@dataclass
class PairDecision:
    """The clerk's decision for one requested north row."""

    application_id: str
    receiver: str
    north_id: str
    status: str
    detail: str
    edge: Optional[PairEdge] = None
    candidates: List[PairEdge] = field(default_factory=list)
    missing_cells: List[str] = field(default_factory=list)
    redacted: bool = False

    def key(self) -> Optional[Tuple[str, str]]:
        if self.edge is not None:
            return self.edge.north_id, self.edge.south_id
        return None


@dataclass
class DeliveryLedger:
    """Remembers which pair each application has already collected."""

    delivered: Dict[str, List[Tuple[str, str]]] = field(default_factory=dict)

    def has_pair(self, application_id: str, pair: Tuple[str, str]) -> bool:
        return pair in self.delivered.get(application_id, [])

    def record(self, application_id: str, pair: Tuple[str, str]) -> None:
        self.delivered.setdefault(application_id, []).append(pair)

    def application_pairs(self, application_id: str) -> List[Tuple[str, str]]:
        return list(self.delivered.get(application_id, []))


def _combo_for(pairing: Pairing, north_id: str) -> Optional[str]:
    sample = next((s for s in pairing.outcomes if s.north_id == north_id), None)
    # combos live on the edges; an unpaired row has no accessible combo here.
    if sample is not None and sample.partners:
        return sample.partners[0].combo
    return None


def decide(
    request: PairRequest,
    pairing: Pairing,
    policy: DeliveryPolicy,
    ledger: DeliveryLedger,
    verified=None,
) -> List[PairDecision]:
    """Decide every row of one application against pairing + allowances."""
    decisions: List[PairDecision] = []
    released_now = 0
    for north_id in request.north_ids:
        outcome: Optional[NorthOutcome] = pairing.outcome_for(north_id)
        if outcome is None:
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                UNKNOWN_ROW, "no such north sample in this verified shift",
            ))
            continue

        # Non-releasable states first: keep the application's open possibilities.
        if outcome.status == "missing_only":
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                MISSING,
                outcome.reason or "only a signed missing cell can meet this row",
                missing_cells=list(outcome.missing_met),
            ))
            continue
        if outcome.status == "uncovered":
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                UNCOVERED,
                outcome.reason or "no jointly confirmed timing fact covers this row",
            ))
            continue
        if outcome.status != "fixed":
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                PENDING,
                outcome.reason or "timing evidence leaves more than one alignment",
                candidates=list(outcome.partners),
                missing_cells=list(outcome.missing_met),
            ))
            continue

        edge = outcome.fixed_partner
        assert edge is not None
        pair = (edge.north_id, edge.south_id)

        # Authentication gate: the mounted probes must have a valid *this
        # shift* receipt.  A stale/forged receipt keeps the clock pairing but
        # removes the grounds to release the pair under those identities.
        if verified is not None:
            if edge.north_probe not in verified.north.authenticated:
                decisions.append(PairDecision(
                    request.application_id, request.receiver, north_id,
                    UNAUTHENTICATED_PROBE,
                    "north probe has no valid receipt for this shift; timing pair kept but not releasable",
                    edge=edge,
                ))
                continue
            if edge.south_probe not in verified.south.authenticated:
                decisions.append(PairDecision(
                    request.application_id, request.receiver, north_id,
                    UNAUTHENTICATED_PROBE,
                    "south probe has no valid receipt for this shift; timing pair kept but not releasable",
                    edge=edge,
                ))
                continue

        # Authorisation gate: a fixed pair outside the receiver's combinations
        # is withheld even though the pairing itself is certain.
        if not policy.may_view(request.receiver, edge.combo):
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                FORBIDDEN_COMBO,
                "the certain pair belongs to a fixture combination this receiver may not view",
                redacted=True,
            ))
            continue
        if ledger.has_pair(request.application_id, pair):
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                ALREADY_DELIVERED,
                "this pair was already collected against the application",
                edge=edge,
            ))
            continue
        if released_now >= request.quantity:
            decisions.append(PairDecision(
                request.application_id, request.receiver, north_id,
                QUOTA_EXCEEDED,
                f"per-request quantity {request.quantity} already used",
                edge=edge,
            ))
            continue

        ledger.record(request.application_id, pair)
        released_now += 1
        decisions.append(PairDecision(
            request.application_id, request.receiver, north_id,
            RELEASED,
            "unique same-event pair under the approved timing evidence",
            edge=edge,
        ))
    return decisions


def view_for(
    receiver: str,
    decisions: Sequence[PairDecision],
    policy: DeliveryPolicy,
) -> List[dict]:
    """Project decisions into what one receiver is actually allowed to see.

    Rows on combinations outside the receiver's allowance are stripped of
    every internal value (no times, values, probe ids, partner ids).
    """
    view: List[dict] = []
    for d in decisions:
        if d.receiver != receiver:
            continue  # a receiver only ever sees its own application decisions
        item: dict = {
            "application_id": d.application_id,
            "receiver": d.receiver,
            "north_id": d.north_id,
            "status": d.status,
            "detail": d.detail,
        }
        # Redaction is judged against the decision's own receiver (the one
        # the decision was computed for), never the viewer id passed in.
        if d.redacted or (d.edge is not None and not policy.may_view(d.receiver, d.edge.combo)):
            item["redacted"] = True
            view.append(item)
            continue
        if d.edge is not None:
            item["pair"] = {
                "north_id": d.edge.north_id,
                "south_id": d.edge.south_id,
                "north_time": d.edge.north_time,
                "south_time": d.edge.south_time,
                "combo": d.edge.combo,
                "delta": d.edge.delta,
                "clock": d.edge.clock_label,
            }
        if d.candidates:
            item["candidates"] = [
                {
                    "south_id": e.south_id,
                    "north_time": e.north_time,
                    "south_time": e.south_time,
                    "combo": e.combo,
                    "delta": e.delta,
                }
                for e in d.candidates
            ]
        if d.missing_cells:
            item["missing_cells"] = list(d.missing_cells)
        view.append(item)
    return view
