"""Isolation service scheduler with institution-verifiable feasibility.

Domain vocabulary (see README.md for the metaphor -> data mapping):

* item         -- a collectible with a vault class (public / private / holding)
* requirement  -- a signed isolation order for one item in one business day
* commitment   -- a signed statement that a workstation offers concrete slots
* slot         -- a (workstation, cabinet, time window, allowed vault classes)
* allocation   -- a matching  requirement -> slot
* witness      -- an independently recomputable proof that no full allocation exists

The institution only trusts records it signed itself (``signing.verify``) and
feasibility/infeasibility evidence that can be recomputed from those records.
Supplier supplied "compatibility groups" are hints and are never trusted.
"""

from .signing import Key, KeyRing, sign_record, verify_record, new_key, SignatureError
from .model import (
    Ledger,
    Item,
    Requirement,
    Commitment,
    Slot,
    parse_requirement,
    parse_commitment,
)
from .engine import Engine, Verdict, Infeasible, Feasible
from .certificate import HallWitness, CoreWitness
from .routes import (
    Leg,
    Route,
    Plan,
    RouteError,
    WorkOrder,
    ClearingReceipt,
    ClearingBook,
    plan_two_isolated_routes,
    validate_plan,
    validate_work_order,
    deliver,
    sign_clearing_receipt,
    parse_clearing_receipt,
    redeliver_after_receipt,
)
from .quota import (
    Quota,
    Flip,
    QuotaError,
    sign_quota,
    parse_quota,
    augmenting_process,
    apply_process,
    quota_respects,
    WithdrawalImpact,
    withdrawal_impact,
    revalidate_after_withdrawal,
)

__all__ = [
    # signing
    "Key",
    "KeyRing",
    "sign_record",
    "verify_record",
    "new_key",
    "SignatureError",
    # model
    "Ledger",
    "Item",
    "Requirement",
    "Commitment",
    "Slot",
    "parse_requirement",
    "parse_commitment",
    # engine
    "Engine",
    "Verdict",
    "Infeasible",
    "Feasible",
    "HallWitness",
    "CoreWitness",
    # routes
    "Leg",
    "Route",
    "Plan",
    "RouteError",
    "WorkOrder",
    "ClearingReceipt",
    "ClearingBook",
    "plan_two_isolated_routes",
    "validate_plan",
    "validate_work_order",
    "deliver",
    "sign_clearing_receipt",
    "parse_clearing_receipt",
    "redeliver_after_receipt",
    # quota
    "Quota",
    "Flip",
    "QuotaError",
    "sign_quota",
    "parse_quota",
    "augmenting_process",
    "apply_process",
    "quota_respects",
    "WithdrawalImpact",
    "withdrawal_impact",
    "revalidate_after_withdrawal",
]
