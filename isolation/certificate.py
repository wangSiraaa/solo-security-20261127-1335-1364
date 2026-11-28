"""Infeasibility certificates that an independent verifier can recompute.

Two kinds are produced:

``HallWitness``
    A set ``S`` of orders whose *eligible* slots ``N(S)`` number fewer than
    ``|S|``.  Since every order needs a distinct slot, ``|N(S)| < |S|`` rules out
    any allocation outright — conflicts can only make things worse.  This is the
    tight-constraint (Hall) witness.  Verification recomputes ``N(S)`` from the
    signed slots alone.

``CoreWitness``
    Used when the eligibility matching is fine but concrete conflicts (a shared
    cabinet, a workstation clearing turnaround) make the set impossible.  It is
    an inclusion-minimal subset that is infeasible, together with the fact that
    removing any single member makes it feasible.  Verification re-runs the
    exact search on the subset.

Both only depend on institution-signed records.  Supplier "compatibility
groups" never enter either certificate.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Tuple


@dataclass(frozen=True)
class HallWitness:
    """``S`` with ``|N(S)| < |S|`` recomputed from signed slots."""

    req_ids: FrozenSet[str]

    @property
    def label(self) -> str:
        return "hall"

    def neighbourhood(self, ledger) -> Dict[str, FrozenSet[str]]:
        from .engine import Engine  # local import avoids a cycle

        eng = Engine(ledger)
        reqs = [ledger.requirement(r) for r in sorted(self.req_ids)]
        return {r.req_id: frozenset(eng.eligible_slot_ids(r)) for r in reqs}

    def verify(self, ledger) -> Tuple[bool, str]:
        for rid in self.req_ids:
            if not ledger.has_requirement(rid):
                return False, f"witness cites unknown requirement {rid!r}"
        nbr = self.neighbourhood(ledger)
        union = set()
        for slots in nbr.values():
            union.update(slots)
        s_size = len(self.req_ids)
        n_size = len(union)
        if n_size < s_size:
            return True, (
                f"Hall violator: |S|={s_size} orders share only |N(S)|={n_size} "
                f"eligible slots -> no injective allocation exists"
            )
        return False, f"not a Hall violator: |S|={s_size}, |N(S)|={n_size}"

    def describe(self, ledger) -> Dict[str, object]:
        nbr = self.neighbourhood(ledger)
        union = sorted({s for slots in nbr.values() for s in slots})
        return {
            "kind": self.label,
            "req_ids": sorted(self.req_ids),
            "eligibility": {k: sorted(v) for k, v in nbr.items()},
            "N_S": union,
            "S_size": len(self.req_ids),
            "N_S_size": len(union),
        }


@dataclass(frozen=True)
class CoreWitness:
    """Inclusion-minimal infeasible subset; verified by exact search."""

    req_ids: FrozenSet[str]

    @property
    def label(self) -> str:
        return "core"

    def verify(self, ledger) -> Tuple[bool, str]:
        from .engine import Engine

        for rid in self.req_ids:
            if not ledger.has_requirement(rid):
                return False, f"witness cites unknown requirement {rid!r}"
        eng = Engine(ledger)
        ids = frozenset(self.req_ids)
        if eng.solve(ids) is not None:
            return False, "core is actually feasible; certificate is invalid"
        # tightness: each single removal must be feasible
        for rid in ids:
            if eng.solve(ids - {rid}) is None:
                return False, f"core is not minimal: still infeasible without {rid!r}"
        return True, (
            f"minimal infeasible core of {len(ids)} orders: infeasible together, "
            f"feasible when any one order is removed"
        )

    def describe(self, ledger) -> Dict[str, object]:
        return {"kind": self.label, "req_ids": sorted(self.req_ids)}
