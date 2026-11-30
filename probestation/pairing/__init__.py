"""Cross-station pairing of the same pressure event from two local clocks.

A pressure pulse is applied once to a fixture and is read at two probe
stations ("north" and "south").  Each station keeps its own local clock; the
two clocks differ by a bounded offset that may drift slowly across a shift.
The pairing room never assumes that nearby local numbers, nearby sequence
indices, or "the closest row" denote the same event -- an event is the same
event only when a *verified* timing model makes the two local times
compatible and every surviving alignment agrees.

The design mirrors the main package's discipline:

* every station observation is signed under a per-station key and bound to a
  fresh shift nonce (replay of another shift fails verification);
* timing evidence comes only from fixture signals that are independently
  reviewable: shared short markers jointly accepted by both stations, and
  shift-start / shift-end reference instants measured locally;
* pairing enumerates *all* alignments consistent with the verified clock
  model, including explicit missing-read cells, so a missing cell can never
  drag the other pairs forward;
* a pair is fixed only when every surviving alignment agrees, otherwise the
  candidates (or the missing observation) are retained as a checkable
  pending state, never guessed;
* delivery additionally enforces the receiver's authorised fixture
  combinations, per-request quantity, and an already-delivered ledger, and a
  restricted receiver cannot see internal values of other combinations.
"""

from .records import (
    DualStationShift,
    JointMarkerFact,
    MissingCell,
    OffsetApproval,
    RejectedItem,
    Sample,
    StationKeybook,
    StationShiftRecord,
    VerifiedShift,
    VerifiedStation,
    build_station_record,
    verify_dual_shift,
)
from .clock import (
    Anchor,
    ClockModel,
    DiscreteModelSet,
    clock_from_verified_facts,
    models_from_approvals,
)
from .matching import (
    MarkerLockStrategy,
    NorthOutcome,
    OffsetBoundStrategy,
    PairEdge,
    Pairing,
    pair_shift,
)
from .delivery import (
    DeliveryLedger,
    DeliveryPolicy,
    PairDecision,
    PairRequest,
    decide,
    view_for,
)

__all__ = [
    "DualStationShift",
    "JointMarkerFact",
    "MissingCell",
    "OffsetApproval",
    "RejectedItem",
    "Sample",
    "StationKeybook",
    "StationShiftRecord",
    "VerifiedShift",
    "VerifiedStation",
    "build_station_record",
    "verify_dual_shift",
    "Anchor",
    "ClockModel",
    "DiscreteModelSet",
    "clock_from_verified_facts",
    "models_from_approvals",
    "MarkerLockStrategy",
    "NorthOutcome",
    "OffsetBoundStrategy",
    "PairEdge",
    "Pairing",
    "pair_shift",
    "DeliveryLedger",
    "DeliveryPolicy",
    "PairDecision",
    "PairRequest",
    "decide",
    "view_for",
]
