"""Coverage-acceptance, reconstructable ledgers, closure, and card issuance.

This module implements the exercise's *issuance* half, on top of the existing
probe-attribution bench.  It is deliberately kept in one place, with three
strictly separated concerns:

1. **The sampling bench's view of one card** (:class:`CardAcceptance`).

   A card is read over a small number of scheduled samplings (its *beats*).
   For every scheduled sampling the bench must end up with exactly one of:

   * a *real observation* -- a signed integer reading taken that sampling;
   * an *explicit missing read* -- a signed ``None`` proving this sampling
     was, for this card, a known non-read.

   The crucial distinction the task keeps asking about is **"read a zero" vs
   "read nothing"**:

   * A genuine instrument zero is a *real observation* with ``value == 0``.
     It is evidence; it satisfies the schedule; it can trip a limit.
   * An empty / gap cell is *absence of observation*.  It is signed as a
     missing read, is bounded by the order's allowance, and has **no value**.

   The card is *complete* only when every scheduled slot is covered by one of
   those kinds.  Any scheduled slot for which neither a real read nor an
   explicit missing-read record exists is an **unknown gap** ("unaccounted"):
   it is neither a zero nor an allowed missing read, and the card may not be
   issued.  (This is exactly the demo's "第 3 次撤掉声明" case: dropping the
   missing-read declaration leaves a hole, not a zero.)

2. **Two ledger disciplines** (:mod:`probestation.ledger`,
   :mod:`probestation.segments`) -- see those modules.  Both copy the
   evidence handed to them, sign their own manufactured records, and never
   let the bench delete or overwrite a submitted observation.  Both end in a
   verifiable :class:`CoverageReceipt` that names the truly covered range and
   *separates* the still-unexplained stretch.

3. **The issuer** (:class:`CardIssuer`).

   The issuer owns the *order policy* -- the number of allowed missing reads,
   the limit/threshold, and the physical card stock -- but **not** the
   sampling evidence and **not** the bench/ledger signing keys.  It accepts a
   coverage receipt only after verifying the receipt's signature under the
   *expected* ledger key, then issues a card only when **all three** hold at
   once:

   * the coverage is complete (no unknown gap);
   * every real value is within the limit (and real zeros are values, checked
     like any other);
   * the authority matches: the missing-read count is within the order's
     allowance, the order has not already been discharged, and the card stock
     is not exhausted.

   Any one failure -- incomplete range, unsafe value, or lack of authority --
   withholds the card.

The bench/ledger side has *no* issuance authority, and the issuer has *no*
sampling evidence: a card is only handed out when *both* sides' inputs agree.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .crypto import mac, verify_mac

# --------------------------------------------------------------------------
# Receipt / coverage record kinds
# --------------------------------------------------------------------------
REAL = "real"            # a signed integer reading (0 is a genuine zero)
MISSING = "missing"      # an explicit, current-card missing-read declaration
ABSENT = "absent"        # a receipt slot that exists but carries neither

BENCH_NAME = "independent-sampling-bench"

MISSING_READ = "missing_read"    # order policy: one declared missing read
UNKNOWN_GAP = "unknown_gap"      # scheduled slot never accounted for
INCOMPLETE = "incomplete"        # schedule not fully settled

COVERAGE_EMPTY = 0     # scheduled slot never appeared at all
COVERAGE_OPEN = 1      # receipt slot present but empty / pending
COVERAGE_REAL = 2      # real read present
COVERAGE_MISSING = 3   # explicit missing read present
_COVERAGE_STATUS = {
    COVERAGE_EMPTY: "empty",
    COVERAGE_OPEN: "open",
    COVERAGE_REAL: "real",
    COVERAGE_MISSING: "missing",
}


def slot_digest(slot: int) -> str:
    """Stable one-way tag for a scheduled slot, used in ledger records."""
    return mac(b"probestation-slot-digest", str(int(slot)))


def bench_sign(body: dict, key: bytes, bench_name: str = BENCH_NAME) -> str:
    """Sign a bench observation body under a bench key."""
    return mac(key, {"accept": body, "bench": bench_name})


def bench_verify(rec: dict, key: bytes, bench_name: str = BENCH_NAME) -> bool:
    """Verify a bench observation record signed by :func:`bench_sign`."""
    if not isinstance(rec, dict) or "bench_tag" not in rec:
        return False
    body = {k: v for k, v in rec.items() if k != "bench_tag"}
    return verify_mac(key, {"accept": body, "bench": bench_name}, rec.get("bench_tag", ""))


# ==========================================================================
# Bench-side acceptance of one card
# ==========================================================================
@dataclass(frozen=True)
class Sample:
    """One entry the sampling bench may submit to the acceptance.

    ``kind`` is :data:`REAL` (then ``value`` is an int, and ``0`` is a real
    zero) or :data:`MISSING` (then ``value`` must be ``None``).
    """

    kind: str
    value: Optional[int]

    @classmethod
    def real(cls, value: int) -> "Sample":
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError("a real sample must be an int (0 included)")
        return cls(REAL, int(value))

    @classmethod
    def missing(cls, why: str = "no read this sampling") -> "Sample":
        return cls(MISSING, None)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "value": self.value}


@dataclass(frozen=True)
class CardCoverage:
    """Verifiable summary of what truly happened for a card.

    Produced by :meth:`CardAcceptance.coverage`.  It is *re-derivable*: an
    independent code can recompute the same conclusion from the observation
    records and compare.  The covered range and the unexplained stretch are
    kept apart on purpose.
    """

    card_id: str
    order_id: str
    slots: Tuple[int, ...]
    covered_slots: Tuple[int, ...]
    real_slots: Tuple[int, ...]
    missing_slots: Tuple[int, ...]
    values: Dict[int, int]
    gaps: Tuple[int, ...]          # scheduled, yet unexplained
    unaccounted: Tuple[int, ...]   # every scheduled slot not covered by a read
                                   # *or* an explicit missing read
    real_zero_slots: Tuple[int, ...]
    missing_count: int
    complete: bool
    sealed: bool

    def as_dict(self) -> dict:
        return {
            "card_id": self.card_id,
            "order_id": self.order_id,
            "slots": list(self.slots),
            "covered_slots": list(self.covered_slots),
            "real_slots": list(self.real_slots),
            "missing_slots": list(self.missing_slots),
            "values": {str(k): v for k, v in sorted(self.values.items())},
            "gaps": list(self.gaps),
            "unaccounted": list(self.unaccounted),
            "real_zero_slots": list(self.real_zero_slots),
            "missing_count": self.missing_count,
            "complete": self.complete,
            "sealed": self.sealed,
        }


# record kinds as stored in a CardAcceptance
_ACCEPT_REAL = "real"
_ACCEPT_MISSING = "missing"


class CardAcceptance:
    """The sampling bench's per-card acceptance log.

    One scheduled sampling = one numbered slot (the task's "第 1/2/3/4 次").
    For each scheduled slot the bench may end up with at most one accepted
    record, of either kind:

    * ``real`` -- :meth:`record_real`, a signed integer (zeros included);
    * ``missing`` -- :meth:`declare_missing`, an signed explicit missing read.

    The acceptance is deliberately *not* a place where the bench may erase
    or overwrite.  Re-submitting the same slot is idempotent if it matches
    the already-accepted record; a different submission for an already
    accepted slot is **rejected** (never silently replaces the first one).

    Because acceptance copies every submission and signs it under the bench's
    own key, **deleting the bench's list afterwards changes nothing**: the
    evidence is already in the receipt stream (see :meth:`coverage`).
    """

    def __init__(
        self,
        card_id: str,
        order_id: str,
        schedule: Sequence[int],
        bench_key: bytes,
        bench_name: str = "independent-sampling-bench",
    ):
        if not schedule:
            raise ValueError("a card schedule must have at least one sampling")
        self.card_id = card_id
        self.order_id = order_id
        self.schedule = tuple(sorted(int(s) for s in schedule))
        if len(set(self.schedule)) != len(self.schedule):
            raise ValueError("schedule slots must be distinct")
        self._key = bench_key
        self._bench_name = bench_name
        self._records: Dict[int, dict] = {}
        self.sealed = False

    # -- internal signing --------------------------------------------------
    def _tag(self, body: dict) -> str:
        return mac(self._key, {"accept": body, "bench": self._bench_name})

    def _copy_and_seal(self, slot: int, kind: str, value: Optional[int]) -> dict:
        body = {
            "card_id": self.card_id,
            "order_id": self.order_id,
            "slot": int(slot),
            "kind": kind,
            "value": value,
            "slot_digest": slot_digest(slot),
            "bench": self._bench_name,
        }
        tag = self._tag(body)
        # The *copy* lives here, signed.  The caller may mutate whatever it
        # passed in afterwards; the accepted evidence is already immutable.
        return {**body, "bench_tag": tag}

    def _reject(self, why: str):
        raise ValueError(why)

    # -- the acceptance API ------------------------------------------------
    def record_real(self, slot: int, value: int) -> dict:
        """Accept a real integer reading for ``slot`` (zero is a real zero)."""
        return self._accept(slot, _ACCEPT_REAL, int(value))

    def declare_missing(self, slot: int, why: Optional[str] = None) -> dict:
        """Accept an explicit missing-read declaration for ``slot``."""
        # A declared missing read is signed with value ``None`` -- it is
        # *absence*, never a zero.
        return self._accept(slot, _ACCEPT_MISSING, None)

    def _accept(self, slot: int, kind: str, value: Optional[int]) -> dict:
        if self.sealed:
            self._reject("acceptance already sealed")
        slot = int(slot)
        if slot not in self.schedule:
            self._reject(f"slot {slot} is not on this card's schedule")
        if kind == _ACCEPT_REAL and (not isinstance(value, int) or isinstance(value, bool)):
            self._reject("real value must be an int")
        if kind == _ACCEPT_MISSING and value is not None:
            self._reject("a missing read carries no value")
        existing = self._records.get(slot)
        if existing is not None:
            if existing["kind"] == kind and existing["value"] == value:
                return existing  # idempotent resubmission
            self._reject(
                f"slot {slot} already accepted as {existing['kind']}; "
                "an accepted observation cannot be overwritten"
            )
        rec = self._copy_and_seal(slot, kind, value)
        self._records[slot] = rec
        return rec

    def seal(self) -> None:
        """Freeze the acceptance: no further submissions."""
        self.sealed = True

    # -- what is true on the bench side -----------------------------------
    def accepted_slots(self) -> Tuple[int, ...]:
        return tuple(sorted(self._records))

    def record_for(self, slot: int) -> Optional[dict]:
        return self._records.get(slot)

    def _signed_ok(self, rec: dict) -> bool:
        body = {k: v for k, v in rec.items() if k != "bench_tag"}
        return verify_mac(self._key, {"accept": body, "bench": self._bench_name}, rec.get("bench_tag", ""))

    def coverage(self) -> CardCoverage:
        """Compute the truly covered range and the unexplained stretch.

        Rules, kept deliberately literal:

        * a ``real`` record covers its slot (even when its value is ``0``);
        * a ``missing`` record is an *explicit* missing read -- it covers its
          slot as a known non-read and is bounded by the order allowance;
        * a scheduled slot with no record is **not** a zero and **not** a
          missing read -- it is an unknown gap;
        * a record that fails its own bench signature is treated as no
          evidence (its slot is a gap).

        ``complete`` is true only when *every* scheduled slot is covered by
        either a real read or an explicit missing read.  ``unaccounted`` is
        exactly the set of scheduled slots that are neither: the still
        unexplained stretch, separated from the covered range.
        """
        real_slots: List[int] = []
        missing_slots: List[int] = []
        values: Dict[int, int] = {}
        real_zero: List[int] = []
        unaccounted: List[int] = []
        for slot in self.schedule:
            rec = self._records.get(slot)
            if rec is None or not self._signed_ok(rec):
                unaccounted.append(slot)
                continue
            if rec["kind"] == _ACCEPT_REAL:
                real_slots.append(slot)
                values[slot] = int(rec["value"])
                if rec["value"] == 0:
                    real_zero.append(slot)
            elif rec["kind"] == _ACCEPT_MISSING:
                missing_slots.append(slot)
            else:  # defensive: an unknown kind is not evidence
                unaccounted.append(slot)
        covered = tuple(sorted(real_slots + missing_slots))
        return CardCoverage(
            card_id=self.card_id,
            order_id=self.order_id,
            slots=self.schedule,
            covered_slots=covered,
            real_slots=tuple(real_slots),
            missing_slots=tuple(missing_slots),
            values=values,
            gaps=tuple(unaccounted),
            unaccounted=tuple(unaccounted),
            real_zero_slots=tuple(real_zero),
            missing_count=len(missing_slots),
            complete=not unaccounted,
            sealed=self.sealed,
        )

    # -- records handed to a ledger ---------------------------------------
    def observation_records(self) -> List[dict]:
        """The accepted, signed observations, in slot order.

        Handed *to* a ledger.  A ledger copies these and signs its own
        wrapper; it cannot alter their meaning, and deleting this list later
        does not retract them.
        """
        return [self._records[s] for s in sorted(self._records)]

    # -- durability (survive a power-loss restart) ------------------------
    def snapshot(self) -> dict:
        """A serialisable copy of the acceptance (signed records included).

        Restoring into a fresh instance yields identical accepted evidence;
        the same bench key is required to re-verify the embedded signatures.
        """
        return {
            "card_id": self.card_id,
            "order_id": self.order_id,
            "schedule": list(self.schedule),
            "sealed": self.sealed,
            "records": [dict(self._records[s]) for s in sorted(self._records)],
        }

    @classmethod
    def restore(
        cls, snap: dict, bench_key: bytes, bench_name: str = BENCH_NAME
    ) -> "CardAcceptance":
        acc = cls(snap["card_id"], snap["order_id"], snap["schedule"], bench_key, bench_name)
        for rec in snap["records"]:
            acc._records[int(rec["slot"])] = dict(rec)
        acc.sealed = bool(snap.get("sealed"))
        return acc


# ==========================================================================
# Coverage receipt used at the issue counter
# ==========================================================================
@dataclass(frozen=True)
class CoverageReceipt:
    """A ledger's signed verdict on what a card's observations truly cover."""

    card_id: str
    order_id: str
    slots: Tuple[int, ...]
    per_slot: Dict[int, str]           # slot -> one of missing/real/absent
    values: Dict[int, int]
    covered_slots: Tuple[int, ...]
    gaps: Tuple[int, ...]
    complete: bool
    records_seen: int
    records_ignored: int
    late: int
    ledger_tag: str = ""
    ledger_name: str = ""
    detail: Tuple[str, ...] = ()

    def body(self) -> dict:
        return {
            "card_id": self.card_id,
            "order_id": self.order_id,
            "slots": list(self.slots),
            "per_slot": {str(k): v for k, v in sorted(self.per_slot.items())},
            "values": {str(k): v for k, v in sorted(self.values.items())},
            "covered_slots": list(self.covered_slots),
            "gaps": list(self.gaps),
            "complete": self.complete,
            "records_seen": self.records_seen,
            "records_ignored": self.records_ignored,
            "late": self.late,
        }

    def as_dict(self) -> dict:
        d = self.body()
        d["ledger"] = self.ledger_name
        d["ledger_tag"] = self.ledger_tag
        d["detail"] = list(self.detail)
        return d

    # -- interpret the per-slot coverage ---------------------------------
    @property
    def real_slots(self) -> Tuple[int, ...]:
        return tuple(s for s in self.slots if self.per_slot.get(s) == REAL)

    @property
    def declared_missing_slots(self) -> Tuple[int, ...]:
        return tuple(s for s in self.slots if self.per_slot.get(s) == MISSING)

    @property
    def missing_count(self) -> int:
        return len(self.declared_missing_slots)

    @property
    def real_zero_slots(self) -> Tuple[int, ...]:
        return tuple(s for s in self.real_slots if self.values.get(s) == 0)


def make_receipt(
    card_id: str,
    order_id: str,
    slots: Sequence[int],
    per_slot: Dict[int, str],
    values: Dict[int, int],
    records_seen: int,
    records_ignored: int,
    late: int,
    key: bytes,
    ledger_name: str,
    detail: Sequence[str] = (),
) -> CoverageReceipt:
    """Build and sign a coverage receipt from a ledger's settled view."""
    slots = tuple(sorted(int(s) for s in slots))
    gaps = tuple(s for s in slots if per_slot.get(s) not in (REAL, MISSING))
    covered = tuple(s for s in slots if per_slot.get(s) in (REAL, MISSING))
    base = CoverageReceipt(
        card_id=card_id,
        order_id=order_id,
        slots=slots,
        per_slot={s: per_slot.get(s, ABSENT) for s in slots},
        values={s: int(values[s]) for s in slots if s in values},
        covered_slots=covered,
        gaps=gaps,
        complete=not gaps,
        records_seen=records_seen,
        records_ignored=records_ignored,
        late=late,
        ledger_name=ledger_name,
        detail=tuple(detail),
    )
    tag = mac(key, {"receipt": base.body(), "ledger": ledger_name})
    return CoverageReceipt(
        card_id=base.card_id, order_id=base.order_id, slots=base.slots,
        per_slot=base.per_slot, values=base.values, covered_slots=base.covered_slots,
        gaps=base.gaps, complete=base.complete, records_seen=base.records_seen,
        records_ignored=base.records_ignored, late=base.late,
        ledger_tag=tag, ledger_name=ledger_name, detail=base.detail,
    )


def verify_receipt(receipt: CoverageReceipt, key: bytes, ledger_name: Optional[str] = None) -> bool:
    """Check a receipt's signature under the expected ledger key/name."""
    if ledger_name is not None and receipt.ledger_name != ledger_name:
        return False
    return verify_mac(key, {"receipt": receipt.body(), "ledger": receipt.ledger_name}, receipt.ledger_tag)


def receipt_agrees_with_coverage(receipt: CoverageReceipt, coverage: CardCoverage) -> bool:
    """Re-derive: does a receipt match the bench's own true coverage?

    The receipt must be in *bijection* with the true per-slot status: same
    complete flag, same covered range, same values, same gaps.  A receipt
    with an extra fabricated value, a dropped missing read, or an invented
    covered slot fails here.  (The issuer uses this as an independent second
    opinion; the bench uses it to refuse a lying ledger.)
    """
    if receipt.card_id != coverage.card_id or receipt.order_id != coverage.order_id:
        return False
    if receipt.slots != coverage.slots:
        return False
    if receipt.complete != coverage.complete:
        return False
    if receipt.covered_slots != coverage.covered_slots:
        return False
    if receipt.gaps != coverage.unaccounted:
        return False
    # values must match exactly, including genuine zeros
    if dict(receipt.values) != dict(coverage.values):
        return False
    want = {}
    for s in coverage.slots:
        if s in coverage.missing_slots:
            want[s] = MISSING
        elif s in coverage.real_slots:
            want[s] = REAL
        else:
            want[s] = ABSENT
    return all(receipt.per_slot.get(s) == want[s] for s in coverage.slots)


# ==========================================================================
# A per-slot view of a coverage receipt
# ==========================================================================
def slot_view(receipt: CoverageReceipt, slot: int) -> str:
    """Human-readable status for one slot, keeping zero and absence distinct."""
    status = receipt.per_slot.get(slot, ABSENT)
    if status == REAL:
        return f"real(value={receipt.values.get(slot)})" + (
            " [genuine zero]" if receipt.values.get(slot) == 0 else ""
        )
    if status == MISSING:
        return "missing_read(explicit)"
    if status == ABSENT:
        return "unknown_gap(not-a-zero, not-a-missing-read)" if slot in receipt.gaps else "absent"
    return status


# ==========================================================================
# Order policy + card stock + issuing
# ==========================================================================
@dataclass
class CardOrder:
    """The issuer's policy for one card: allowance, limit, and authority.

    This is the *only* place an "allowed number of missing reads" lives.  The
    bench cannot widen it; a ledger cannot hide under it.
    """

    order_id: str
    card_id: str
    allowed_missing: int
    limit: float
    limit_name: str = "upper"

    def __post_init__(self):
        if self.allowed_missing < 0:
            raise ValueError("allowed_missing must be >= 0")
        if self.limit_name not in ("upper", "lower"):
            raise ValueError("limit_name must be 'upper' or 'lower'")

    def value_within_limit(self, value: int) -> bool:
        if self.limit_name == "upper":
            return value <= self.limit
        return value >= self.limit


class CardStock:
    """Physical cards, keyed by batch/serial.  Lifetime is the issuer's."""

    def __init__(self, serials: Iterable[str]):
        self._remaining: Set[str] = set(serials)

    def remaining(self) -> int:
        return len(self._remaining)

    def issue_one(self, authority: str) -> Optional[str]:
        # Pop an arbitrary-but-stable serial (does not leak order info).
        if not self._remaining:
            return None
        serial = sorted(self._remaining)[0]
        self._remaining.discard(serial)
        return serial


@dataclass
class IssuedCard:
    order_id: str
    card_id: str
    serial: str
    values: Dict[int, int]
    missing_slots: Tuple[int, ...]
    coverage_gaps: Tuple[int, ...]
    receipt: CoverageReceipt

    def as_dict(self) -> dict:
        return {
            "order_id": self.order_id,
            "card_id": self.card_id,
            "serial": self.serial,
            "values": {str(k): v for k, v in sorted(self.values.items())},
            "missing_slots": list(self.missing_slots),
            "coverage_gaps": list(self.coverage_gaps),
            "receipt": self.receipt.as_dict(),
        }


@dataclass
class Withheld:
    """Why a card was *not* handed out (or a duplicate was refused)."""

    order_id: str
    card_id: str
    reason: str
    detail: Tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "verdict": "withheld",
            "order_id": self.order_id,
            "card_id": self.card_id,
            "reason": self.reason,
            "detail": list(self.detail),
        }


@dataclass
class CardIssuer:
    """Issues physical cards; owns policy + stock; verifies coverage receipts.

    It does **not** own the bench or ledger key and is never given their
    observations -- only a signed :class:`CoverageReceipt` (which it verifies
    under the expected ledger key/name).  It applies three gates, in order:

    1. **coverage** -- no unknown gap;
    2. **safety** -- every real value (zeros included) within the limit;
    3. **authority** -- missing reads within allowance, order not already
       discharged, stock available.

    It will not issue unless all three pass.
    """

    ledger_key: bytes
    ledger_name: str = "order-intake-ledger"
    stock: CardStock = field(default_factory=lambda: CardStock(()))
    _issued: List[IssuedCard] = field(default_factory=list)
    _withheld: List[Withheld] = field(default_factory=list)

    def issued(self) -> List[IssuedCard]:
        return list(self._issued)

    def withheld(self) -> List[Withheld]:
        return list(self._withheld)

    def already_discharged(self, order_id: str) -> bool:
        return any(c.order_id == order_id for c in self._issued)

    def issue(self, order: CardOrder, receipt: CoverageReceipt) -> object:
        # 0. receipts must be authentic and about *this* order/card.
        if not verify_receipt(receipt, self.ledger_key, self.ledger_name):
            return self._withhold(order, "unauthenticated-receipt",
                                  "receipt does not verify under the expected ledger key")
        if receipt.order_id != order.order_id or receipt.card_id != order.card_id:
            return self._withhold(order, "wrong-order-or-card",
                                  "receipt belongs to a different order/card")

        # 1. coverage gate.
        if not receipt.complete or receipt.gaps:
            return self._withhold(
                order,
                "incomplete-coverage",
                f"unaccounted scheduled slots: {sorted(receipt.gaps)} "
                "(neither a real read nor an explicit missing read)",
            )

        # 2. safety gate -- zeros are values, checked like any other.
        bad = [s for s in receipt.real_slots if not order.value_within_limit(receipt.values[s])]
        if bad:
            return self._withhold(
                order,
                "unsafe-value",
                f"real readings {[(s, receipt.values[s]) for s in bad]} exceed "
                f"{order.limit_name} limit {order.limit}",
            )

        # 3. authority gate.
        if receipt.missing_count > order.allowed_missing:
            return self._withhold(
                order,
                "over-allowance",
                f"{receipt.missing_count} explicit missing reads > allowed "
                f"{order.allowed_missing}",
            )
        if self.already_discharged(order.order_id):
            return self._withhold(order, "already-discharged",
                                  "this order has already been issued a card")
        serial = self.stock.issue_one(order.order_id)
        if serial is None:
            return self._withhold(order, "no-stock", "the physical card stock is exhausted")

        card = IssuedCard(
            order_id=order.order_id,
            card_id=order.card_id,
            serial=serial,
            values=dict(receipt.values),
            missing_slots=receipt.declared_missing_slots,
            coverage_gaps=receipt.gaps,
            receipt=receipt,
        )
        self._issued.append(card)
        return card

    def _withhold(self, order: CardOrder, reason: str, detail: str) -> Withheld:
        w = Withheld(order.order_id, order.card_id, reason, (detail,))
        self._withheld.append(w)
        return w
