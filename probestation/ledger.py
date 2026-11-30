"""Observable sequential intake ledger: per-sampling acceptance and receipts.

This is the "台上逐次把实读或漏读送到可恢复的顺序受理账" discipline from
the task.  The bench keeps putting each sampling's accepted record into an
**append-only, recoverable, sequential intake ledger**, and may only proceed
to the next beat once it has that beat's *intake receipt*.  Acceptance must
stay reachable: if the link to the ledger was down when it was time to submit
beat ``b``, the receipt is missing and the bench **must not continue** until
it re-submits and obtains the receipt (``resume``).  At shift close the
intake ledger and the bench reconcile the *reservation* (which beats the
session said it would produce) against the *continuous* receipts.

Model
-----
* The bench has an :class:`~probestation.issuance.CardAcceptance` (it copies
  and signs every observation; zeros are real, gaps are unknown).
* Before sampling, the bench passes the current card's scheduled slots to
  :meth:`IntakeLedger.open`.  The ledger snapshots a *reservation* into an
  append-only ``_appended`` list (durable) and hands it to the bench.  The
  ledger keeps a mutable ``_consumed`` copy which, if an entry is lost, can
  be deregistered from that copy and *re-derived* from the durable
  ``_appended`` snapshot (:meth:`IntakeLedger.resync_reservation`).
* Per beat the bench :meth:`submit
  <IntakeLedger.submit>`s and receives a signed per-slot intake receipt, which
  it must present at shift close.
* :meth:`IntakeLedger.close` verifies the *reservation* against the
  *continuous receipts*: every reserved slot must have exactly one intake
  receipt, contiguous, none duplicated, none invented, and every receipt
  must belong to this card/order.  Any break yields an incomplete coverage
  receipt with the missing slot(s) explicitly separated.

The intake ledger copies the bench's signed observations, signs its own
records under *its* key (the key the issuer will verify receipts with), and
never relies on the bench's list still existing.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from .crypto import mac, verify_mac
from .issuance import (
    ABSENT,
    MISSING,
    REAL,
    CardAcceptance,
    CardCoverage,
    CoverageReceipt,
    bench_verify,
    make_receipt,
    slot_digest,
    verify_receipt,
)

LEDGER_NAME = "order-intake-ledger"


@dataclass
class IntakeReceipt:
    """A signed acknowledgement for one accepted sampling (one slot)."""

    card_id: str
    order_id: str
    slot: int
    slot_digest: str
    kind: str            # intake.real / intake.missing
    seq: int             # monotonic position in the ledger
    ledger_tag: str

    def body(self) -> dict:
        return {
            "card_id": self.card_id,
            "order_id": self.order_id,
            "slot": self.slot,
            "slot_digest": self.slot_digest,
            "kind": self.kind,
            "seq": self.seq,
        }

    def as_dict(self) -> dict:
        d = self.body()
        d["ledger_tag"] = self.ledger_tag
        return d


INTAKE_REAL = "intake.real"
INTAKE_MISSING = "intake.missing"


@dataclass
class Reconciliation:
    """The result of reconciling a reservation against continuous receipts."""

    card_id: str
    order_id: str
    reserved: Tuple[int, ...]
    received: Tuple[int, ...]
    missing: Tuple[int, ...]           # reserved slots with no receipt
    extra: Tuple[int, ...]             # receipts for slots never reserved
    duplicated: Tuple[int, ...]        # slots acknowledged more than once
    broken: bool
    detail: Tuple[str, ...] = ()

    def as_dict(self) -> dict:
        return {
            "card_id": self.card_id,
            "order_id": self.order_id,
            "reserved": list(self.reserved),
            "received": list(self.received),
            "missing": list(self.missing),
            "extra": list(self.extra),
            "duplicated": list(self.duplicated),
            "broken": self.broken,
            "detail": list(self.detail),
        }


class IntakeLedger:
    """Append-only, recoverable, sequential intake ledger with receipts."""

    def __init__(self, name: str = LEDGER_NAME, key: Optional[bytes] = None):
        self.name = name
        self._key = key if key is not None else secrets.token_bytes(32)
        self._appended: List[dict] = []          # durable reservation entries
        self._consumed: Dict[int, dict] = {}     # live per-slot view (recoverable)
        self._receipts: List[IntakeReceipt] = []  # continuous receipts
        self._evidence: Dict[int, dict] = {}       # ledger's own copied observations
        self._seq = 0
        self._open: Optional[dict] = None        # current card context

    # -- signing -----------------------------------------------------------
    def sign_key(self) -> bytes:
        return self._key

    def _tag(self, body: dict) -> str:
        return mac(self._key, {"intake": body, "ledger": self.name})

    def verify_intake(self, receipt: IntakeReceipt) -> bool:
        return verify_mac(
            self._key,
            {"intake": receipt.body(), "ledger": self.name},
            receipt.ledger_tag,
        )

    def verify_receipt(self, receipt: CoverageReceipt) -> bool:
        return verify_receipt(receipt, self._key, self.name)

    # -- reservation + recovery -------------------------------------------
    def open(self, card_id: str, order_id: str, schedule: Sequence[int]) -> dict:
        """Snapshot a fresh reservation for one card; return it to the bench."""
        if self._open is not None:
            raise ValueError("a card is already open on this intake ledger")
        slots = tuple(sorted(int(s) for s in schedule))
        reservation = {
            "card_id": card_id,
            "order_id": order_id,
            "slots": slots,
            "state": "reserved",
        }
        self._open = reservation
        self._appended = [reservation]   # durable snapshot (append-only)
        self._consumed = {s: {"slot": s, "slot_digest": slot_digest(s), "status": "reserved"}
                          for s in slots}
        self._receipts = []
        self._evidence = {}
        self._seq = 0
        return dict(reservation)

    def resync_reservation(self) -> dict:
        """Re-derive the live reservation view from the durable snapshot.

        A lost reservation entry on the live side is *recovered* here: the
        consumed copy is rebuilt from ``_appended`` (the append-only snapshot).
        Returns the recovered reservation.  Receipts already issued are
        preserved (they are a separate continuous stream).
        """
        if not self._appended:
            raise ValueError("nothing to resync: no reservation was ever appended")
        res = self._appended[0]
        self._consumed = {
            s: {"slot": s, "slot_digest": slot_digest(s), "status": "reserved"}
            for s in res["slots"]
        }
        # Replay accepted receipts so the consumed view is consistent again.
        for rc in self._receipts:
            if rc.slot in self._consumed:
                self._consumed[rc.slot]["status"] = "accepted"
        return dict(res)

    def reservation_reachable(self) -> bool:
        """Is the current reservation retrievable from the durable snapshot?"""
        if self._open is None or not self._appended:
            return False
        return self._appended[0]["slots"] == tuple(self._open["slots"])

    # -- durability (survive a power-loss restart) ------------------------
    def snapshot(self) -> dict:
        """Serialisable copy of the whole intake ledger (durable state)."""
        return {
            "name": self.name,
            "appended": [dict(r) for r in self._appended],
            "consumed": {int(k): dict(v) for k, v in self._consumed.items()},
            "receipts": [r.as_dict() for r in self._receipts],
            "evidence": {int(k): dict(v) for k, v in self._evidence.items()},
            "seq": self._seq,
            "open": dict(self._open) if self._open else None,
        }

    @classmethod
    def restore(cls, snap: dict, key: bytes, name: Optional[str] = None) -> "IntakeLedger":
        led = cls(name or snap.get("name", LEDGER_NAME), key=key)
        led._appended = [dict(r) for r in snap["appended"]]
        led._consumed = {int(k): dict(v) for k, v in snap["consumed"].items()}
        led._receipts = [
            IntakeReceipt(
                r["card_id"], r["order_id"], int(r["slot"]), r["slot_digest"],
                r["kind"], int(r["seq"]), r["ledger_tag"],
            )
            for r in snap["receipts"]
        ]
        led._evidence = {int(k): dict(v) for k, v in snap["evidence"].items()}
        led._seq = int(snap["seq"])
        led._open = dict(snap["open"]) if snap.get("open") else None
        return led

    # -- per-beat submission ----------------------------------------------
    def submit(
        self, card_id: str, order_id: str, slot: int, observation: Optional[dict] = None
    ) -> IntakeReceipt:
        """Accept one already-recorded slot and return its intake receipt.

        ``observation`` is the bench-signed record for this slot (as produced
        by :meth:`CardAcceptance.record_real` / :meth:`declare_missing`).  The
        ledger **copies it** into its own durable evidence store and signs the
        copy under its own intake key.  Once accepted, deleting the bench's
        list cannot retract the evidence -- but an observation lacking the
        bench's own signature is refused.
        """
        if self._open is None:
            raise ValueError("no card open on this intake ledger")
        if (self._open["card_id"], self._open["order_id"]) != (card_id, order_id):
            raise ValueError("submission does not match the open card")
        slot = int(slot)
        if slot not in self._consumed:
            raise ValueError(f"slot {slot} is not reserved on this ledger")
        if observation is not None:
            if not isinstance(observation, dict) or not bench_verify(
                observation, self._bench_key()
            ):
                raise ValueError(f"slot {slot}: observation is not bench-signed")
            if int(observation.get("slot", -999)) != slot:
                raise ValueError("observation slot does not match submission slot")
            if observation.get("card_id") != card_id or observation.get("order_id") != order_id:
                raise ValueError("observation belongs to another card/order")
        if self._consumed[slot]["status"] == "accepted":
            # Idempotent: return the existing receipt for this slot.
            for rc in self._receipts:
                if rc.slot == slot:
                    return rc
            raise ValueError("inconsistent state: accepted slot without receipt")
        if observation is None:
            # No evidence copy available -> cannot make the slot stand.
            raise ValueError(f"slot {slot}: no signed observation to accept")
        self._evidence[slot] = dict(observation)   # the ledger's *own* copy
        self._seq += 1
        rec = self._consumed[slot]
        rec["status"] = "accepted"
        body = {
            "card_id": card_id,
            "order_id": order_id,
            "slot": slot,
            "slot_digest": rec["slot_digest"],
            "kind": INTAKE_REAL,
            "seq": self._seq,
        }
        receipt = IntakeReceipt(
            card_id, order_id, slot, rec["slot_digest"], INTAKE_REAL, self._seq,
            self._tag(body),
        )
        if receipt not in self._receipts:
            self._receipts.append(receipt)
        return receipt

    def attach_bench_key(self, bench_key: bytes) -> None:
        """Give the intake ledger the bench key, to verify copied evidence."""
        self._bench_key_store = bench_key

    def _bench_key(self) -> bytes:
        key = getattr(self, "_bench_key_store", None)
        if key is None:
            raise RuntimeError("intake ledger needs the bench key to verify observations")
        return key

    def evidence_available(self, slot: int) -> bool:
        """True iff the ledger holds its own signed copy for ``slot``."""
        return slot in self._evidence

    def is_accepted(self, slot: int) -> bool:
        return slot in self._consumed and self._consumed[slot]["status"] == "accepted"

    def receipt_for(self, slot: int) -> Optional[IntakeReceipt]:
        for rc in self._receipts:
            if rc.slot == slot:
                return rc
        return None

    # -- close: reconcile reservation vs continuous receipts -------------
    def reconcile(self, card_id: str, order_id: str, schedule: Sequence[int]) -> Reconciliation:
        reserved = tuple(sorted(int(s) for s in schedule))
        received = tuple(sorted(rc.slot for rc in self._receipts))
        missing = tuple(s for s in reserved if s not in received)
        extra = tuple(s for s in received if s not in reserved)
        dup = tuple(
            s for s in reserved
            if sum(1 for rc in self._receipts if rc.slot == s) > 1
        )
        detail: List[str] = []
        if missing:
            detail.append(f"no intake receipt for reserved slots {list(missing)}")
        if extra:
            detail.append(f"receipts for unreserved slots {list(extra)}")
        if dup:
            detail.append(f"duplicated intake receipts for slots {list(dup)}")
        no_evidence = tuple(
            s for s in reserved if s in received and s not in self._evidence
        )
        if no_evidence:
            detail.append(f"receipt but no copied observation for slots {list(no_evidence)}")
        for rc in self._receipts:
            if (rc.card_id, rc.order_id) != (card_id, order_id):
                detail.append(f"receipt seq {rc.seq} belongs to another card/order")
        if not self.reservation_reachable():
            detail.append("durable reservation snapshot unavailable")
        return Reconciliation(
            card_id=card_id, order_id=order_id, reserved=reserved,
            received=received, missing=missing, extra=extra, duplicated=dup,
            broken=bool(missing or extra or dup or detail),
            detail=tuple(detail),
        )

    def close(
        self,
        card_id: str,
        order_id: str,
        schedule: Sequence[int],
        acceptance: Optional[CardAcceptance] = None,
    ) -> Tuple[CoverageReceipt, Reconciliation]:
        """Close the intake ledger and emit a signed coverage receipt.

        Coverage comes from the **ledger's own copied observation records**
        (never from a live bench list that may have been deleted).  A slot
        with a reconciled intake receipt and a valid signed observation is
        covered; anything else is a gap.  The receipt is signed under this
        ledger's key and the issuer will verify it against the expected
        ledger key/name.

        ``acceptance`` is accepted for call-site convenience but is **not
        consulted**: the ledger must stand on its own durable evidence even
        if the bench has lost its live list.
        """
        recon = self.reconcile(card_id, order_id, schedule)
        per_slot: Dict[int, str] = {}
        values: Dict[int, int] = {}
        seen = 0
        ignored = 0
        late = 0
        # Coverage comes from the ledger's *own copied evidence* (never from a
        # live bench list that may since have been deleted).  A slot is covered
        # only if it both has a continuous intake receipt and a valid signed
        # observation copy in the ledger.
        for slot, rec in sorted(self._evidence.items()):
            seen += 1
            slot = int(slot)
            if rec.get("card_id") != card_id or rec.get("order_id") != order_id:
                ignored += 1
                continue
            if slot not in recon.reserved:
                late += 1
                ignored += 1
                continue
            if not self.is_accepted(slot):
                ignored += 1
                continue
            if not bench_verify(rec, self._bench_key()):
                ignored += 1
                continue
            if rec["kind"] == "real":
                per_slot[slot] = REAL
                values[slot] = int(rec["value"])
            elif rec["kind"] == "missing":
                per_slot[slot] = MISSING
            else:
                ignored += 1
        for slot in recon.reserved:
            per_slot.setdefault(slot, ABSENT)

        detail = list(recon.detail)
        if recon.broken:
            detail.append("reservation/receipts do not reconcile continuously")
        receipt = make_receipt(
            card_id, order_id, recon.reserved, per_slot, values,
            records_seen=seen, records_ignored=ignored, late=late,
            key=self._key, ledger_name=self.name, detail=detail,
        )
        return receipt, recon
