"""Two-segment order fulfilment on top of real credentials and seals.

Chosen route
------------
This implementation chooses the **separately-redeemable pickup items** route
(not the frozen-whole-show route).  Each paid segment is its own redeemable
pickup item.  When a suspension lands between the two:

* segment 1's *already watched* fact is preserved and is **never** re-counted as
  a new delivery;
* segment 2, if it cannot lawfully be watched through, becomes a make-up-able
  **back-order** rather than a delivered item;
* the original two-segment arrangement is closed for good -- it does not
  reopen -- while the back-order can still be redeemed later under its own
  separate screening once the licence is restored.

Settlement always follows the portion actually watched, and a full show is only
counted when there is real evidence (a delivered + viewed segment) for every
paid segment.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable

from .canonical import canonical_hash
from .errors import (
    DeliveryBlockedError,
    GranularityError,
    InvalidIssuanceState,
    IssuanceError,
    UnknownItemError,
    WitnessMismatchError,
)
from .issuance import (
    SEGMENT,
    WHOLE_PAGE,
    Cabinet,
    Credential,
    Fabrication,
    Hall,
    IssuanceOffice,
    Witness,
)


# ---------------------------------------------------------------------------
# orders
# ---------------------------------------------------------------------------


@dataclass
class OrderSegment:
    segment_id: str
    text: str
    lock_id: str
    kind: str
    credential: Credential
    delivered: bool = False
    viewed: bool = False
    viewed_epoch: int | None = None
    backorder: "BackOrder | None" = None
    witness: Witness | None = None
    pending_receipt: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "segment_id": self.segment_id,
            "text": self.text,
            "lock_id": self.lock_id,
            "kind": self.kind,
            "credential_id": self.credential.credential_id,
            "delivered": self.delivered,
            "viewed": self.viewed,
            "viewed_epoch": self.viewed_epoch,
            "pending_receipt": self.pending_receipt,
            "backorder_id": self.backorder.backorder_id if self.backorder else None,
            "has_witness": self.witness is not None,
        }


@dataclass
class BackOrder:
    backorder_id: str
    order_id: str
    segment_id: str
    credential_id: str
    reason: str
    stroke: str | None = None
    redeemed: bool = False
    redeemed_epoch: int | None = None
    slip_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "backorder_id": self.backorder_id,
            "order_id": self.order_id,
            "segment_id": self.segment_id,
            "credential_id": self.credential_id,
            "reason": self.reason,
            "stroke": self.stroke,
            "make_up_able": True,
            "redeemed": self.redeemed,
            "redeemed_epoch": self.redeemed_epoch,
            "slip_id": self.slip_id,
        }


@dataclass
class Order:
    order_id: str
    customer: str
    package_id: str
    hall: Hall
    location: str
    screening_id: str
    segments: list[OrderSegment]
    paid_segments: int = 2
    paid: bool = True
    state: str = "created"  # created | closed
    settlement: dict[str, Any] | None = None
    suspended: bool = False
    created_epoch: int = 0

    def segment(self, segment_id: str) -> OrderSegment:
        for seg in self.segments:
            if seg.segment_id == segment_id:
                return seg
        raise UnknownItemError(f"order {self.order_id} has no segment {segment_id!r}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "order_id": self.order_id,
            "customer": self.customer,
            "package_id": self.package_id,
            "hall_id": self.hall.hall_id,
            "location": self.location,
            "screening_id": self.screening_id,
            "state": self.state,
            "suspended": self.suspended,
            "paid": self.paid,
            "paid_segments": self.paid_segments,
            "segments": [s.to_dict() for s in self.segments],
            "settlement": self.settlement,
        }


# ---------------------------------------------------------------------------
# fulfilment office
# ---------------------------------------------------------------------------


class FulfilmentOffice:
    def __init__(self, office: IssuanceOffice):
        self.office = office
        self.studio = office.studio
        self.seals = office.seals
        self._orders: dict[str, Order] = {}
        self._backorders: dict[str, BackOrder] = {}
        self._epoch = 0

    def _tick(self) -> int:
        self._epoch += 1
        return self._epoch

    # -- creation --

    def create_order(
        self,
        *,
        customer: str,
        package_id: str,
        hall: Hall,
        screening_id: str,
        segments: Iterable[dict[str, Any]],
        location: str | None = None,
        paid_segments: int | None = None,
        order_id: str | None = None,
    ) -> Order:
        built: list[OrderSegment] = []
        for spec in segments:
            kind = spec.get("kind", SEGMENT)
            fabric: Fabrication = self.office.fabricate(spec["lock_id"])
            if kind == SEGMENT:
                cred = self.office.issue_segment(
                    fabric, segment_id=spec["segment_id"], text=spec.get("text")
                )
            elif kind == WHOLE_PAGE:
                cred = self.office.issue_whole(
                    [fabric],
                    segment_names={fabric.fabrication_id: spec["segment_id"]},
                )
            else:
                raise GranularityError(f"unknown issuance granularity {kind!r}")
            text = spec.get("text", self.studio.get_lock(spec["lock_id"])["profile"]["text"])
            built.append(
                OrderSegment(
                    segment_id=spec["segment_id"],
                    text=text,
                    lock_id=spec["lock_id"],
                    kind=kind,
                    credential=cred,
                )
            )
        if not built:
            raise IssuanceError("an order needs at least one segment")
        oid = order_id or "ord_" + canonical_hash(
            {
                "customer": customer,
                "package_id": package_id,
                "screening": screening_id,
                "segments": [s.segment_id for s in built],
                "epoch": self._epoch,
            }
        )[:16]
        order = Order(
            order_id=oid,
            customer=customer,
            package_id=package_id,
            hall=hall,
            location=location or hall.location,
            screening_id=screening_id,
            segments=built,
            paid_segments=paid_segments if paid_segments is not None else len(built),
            created_epoch=self._tick(),
        )
        self._orders[oid] = order
        return order

    def get_order(self, order_id: str) -> Order:
        try:
            return self._orders[order_id]
        except KeyError as exc:
            raise UnknownItemError(f"unknown order {order_id!r}") from exc

    # -- seals --

    def cut_seal(self, order_id: str, segment_id: str, *, cabinet: Cabinet) -> dict[str, Any]:
        order = self.get_order(order_id)
        seg = order.segment(segment_id)
        if order.state == "closed":
            raise InvalidIssuanceState(f"order {order_id} is closed; no new seal")
        if not cabinet.reads_seal(seg.kind):
            raise GranularityError(f"cabinet {cabinet.cabinet_id} cannot physically read {seg.kind} seals")
        if not order.hall.allows(seg.kind):
            raise GranularityError(
                f"hall {order.hall.hall_id} does not accept {seg.kind} issuance"
            )
        seal = self.seals.cut(
            hall_id=order.hall.hall_id,
            segment_id=segment_id,
            screening_id=order.screening_id,
            credential_id=seg.credential.credential_id,
            kind=seg.kind,
        )
        return seal.to_dict()

    # -- pickup / delivery --

    def begin_pickup(self, order_id: str, segment_id: str) -> dict[str, Any]:
        """Start a pickup whose receipt is still in transit.

        The segment is *not* yet counted as delivered.  Between ``begin_pickup``
        and ``confirm_pickup`` a suspension can land, and the in-transit item
        must then become a back-order rather than a completed delivery.
        """

        order = self.get_order(order_id)
        seg = order.segment(segment_id)
        if order.state == "closed":
            raise InvalidIssuanceState(f"order {order_id} is closed")
        if seg.delivered:
            raise InvalidIssuanceState(f"segment {segment_id} already delivered")
        seg.pending_receipt = True
        return {
            "order_id": order_id,
            "segment_id": segment_id,
            "status": "receipt_in_transit",
            "delivered": False,
        }

    def confirm_pickup(
        self,
        order_id: str,
        segment_id: str,
        *,
        cabinet: Cabinet,
        mark_viewed: bool = True,
    ) -> dict[str, Any]:
        order = self.get_order(order_id)
        seg = order.segment(segment_id)
        if not seg.pending_receipt:
            raise InvalidIssuanceState(
                f"segment {segment_id} has no pickup in transit to confirm"
            )
        if seg.backorder is not None:
            # A prior confirm already converted this in-transit item into a
            # make-up-able back-order; do not duplicate it.
            return {
                "order_id": order_id,
                "segment_id": segment_id,
                "delivered": False,
                "backorder": seg.backorder.to_dict(),
                "reason": seg.backorder.reason,
            }
        result = self.pickup(
            order_id, segment_id, cabinet=cabinet, mark_viewed=mark_viewed
        )
        if result.get("delivered"):
            seg.pending_receipt = False
        return result

    def pickup(
        self,
        order_id: str,
        segment_id: str,
        *,
        cabinet: Cabinet,
        mark_viewed: bool = True,
    ) -> dict[str, Any]:
        order = self.get_order(order_id)
        seg = order.segment(segment_id)

        if order.state == "closed":
            raise InvalidIssuanceState(
                f"order {order_id} is closed; the old arrangement does not reopen"
            )
        if seg.delivered:
            raise InvalidIssuanceState(
                f"segment {segment_id} was already delivered; it is not a new delivery"
            )
        if not order.hall.allows(seg.kind):
            raise GranularityError(
                f"hall {order.hall.hall_id} does not accept {seg.kind} issuance"
            )

        # Ensure an effective seal exists for this window (cut at most once).
        seal = self.seals.effective_seal(
            hall_id=order.hall.hall_id,
            segment_id=segment_id,
            screening_id=order.screening_id,
        )
        if seal is None:
            seal = self.seals.cut(
                hall_id=order.hall.hall_id,
                segment_id=segment_id,
                screening_id=order.screening_id,
                credential_id=seg.credential.credential_id,
                kind=seg.kind,
            )

        # A credential sealed against a superseded revision cannot ratify the
        # old show, and a new same-named primitive cannot stand in for it.
        self.office.check_current(seg.credential)

        # Refuse to deliver a revoked stroke to anyone picking up later, even
        # if the seal was cut before the revocation.
        revoked = self.office.revoked_hits(seg.credential)
        if revoked:
            seg.backorder = BackOrder(
                backorder_id="bo_" + canonical_hash(
                    {"order": order_id, "segment": segment_id, "stroke": revoked}
                )[:16],
                order_id=order_id,
                segment_id=segment_id,
                credential_id=seg.credential.credential_id,
                reason="revoked_stroke",
                stroke=revoked[0],
            )
            self._backorders[seg.backorder.backorder_id] = seg.backorder
            return {
                "order_id": order_id,
                "segment_id": segment_id,
                "delivered": False,
                "backorder": seg.backorder.to_dict(),
                "reason": "revoked_stroke",
                "revoked_strokes": revoked,
            }

        # Viewing additionally requires the cabinet to be legally able to show.
        if not cabinet.can_view(seg.credential):
            return {
                "order_id": order_id,
                "segment_id": segment_id,
                "delivered": False,
                "stopped": True,
                "reason": "cabinet_not_viewable",
                "cabinet_status": cabinet.status,
                "day_qualified": cabinet.day_qualified,
            }

        # Deliver for real: the pickup image is the sealed lock canvas.
        image = self.studio.get_lock(seg.lock_id)["canvas"]["matrix"]
        self.seals.start(
            hall_id=order.hall.hall_id,
            segment_id=segment_id,
            screening_id=order.screening_id,
        )
        seg.delivered = True
        if mark_viewed:
            seg.viewed = True
            seg.viewed_epoch = self._tick()
        slip = cabinet.record_slip(
            customer=order.customer,
            order_id=order_id,
            segment_id=segment_id,
            image=image,
            decision=None,
        )
        return {
            "order_id": order_id,
            "segment_id": segment_id,
            "delivered": True,
            "viewed": seg.viewed,
            "seal_id": seal.seal_id,
            "slip_id": slip.slip_id,
            "image": image,
        }

    # -- witnesses --

    def issue_witness(
        self,
        order_id: str,
        segment_id: str,
        *,
        suspension_id: str,
        statement: str = "unaffected_by_suspension",
    ) -> Witness:
        """Bind an 'unaffected' statement to one segment's exact proof."""

        order = self.get_order(order_id)
        seg = order.segment(segment_id)
        fab = self.office.get_fabrication(seg.credential.segments[0].fabrication_id)
        witness = Witness(
            witness_id="wit_" + canonical_hash(
                {"fab": fab.proof_hash, "suspension": suspension_id, "text": statement}
            )[:16],
            proof_hash=fab.proof_hash,
            statement=statement,
            suspension_id=suspension_id,
        )
        seg.witness = witness
        return witness

    def validate_witness(self, witness: Witness, fabrication: Fabrication) -> dict[str, Any]:
        if not witness.applies_to(fabrication):
            raise WitnessMismatchError(
                f"witness {witness.witness_id} was written for proof {witness.proof_hash[:12]} "
                f"but is being applied to {fabrication.proof_hash[:12]}"
            )
        return {"valid": True, "witness_id": witness.witness_id, "proof_hash": fabrication.proof_hash}

    # -- make-up + settlement --

    def request_makeup(self, order_id: str) -> dict[str, Any]:
        """Using the original order, list the make-up-able back-orders.

        The already-viewed segment is reported as viewed, never as a pending
        new delivery.
        """

        order = self.get_order(order_id)
        viewed = [s.segment_id for s in order.segments if s.viewed]
        makeups = [
            s.backorder.to_dict()
            for s in order.segments
            if s.backorder is not None and not s.backorder.redeemed
        ]
        return {
            "order_id": order_id,
            "viewed": viewed,
            "make_up_able": makeups,
            "note": "viewed segments are not re-delivered; back-orders are separate",
        }

    def settle(self, order_id: str, *, suspension_id: str | None = None) -> dict[str, Any]:
        """Settle by the portion actually watched; close the old arrangement."""

        order = self.get_order(order_id)
        if order.state == "closed":
            raise InvalidIssuanceState(
                f"order {order_id} is already settled; the old arrangement does not reopen"
            )

        viewed = [s for s in order.segments if s.viewed]
        backorders = [
            s.backorder
            for s in order.segments
            if s.backorder is not None and not s.backorder.redeemed
        ]
        undelivered_non_backorder = [
            s.segment_id
            for s in order.segments
            if not s.delivered and s.backorder is None
        ]

        watched_count = len(viewed)
        owed_count = len(backorders)
        # A full show is only counted when every paid segment has real, watched
        # evidence.  A back-order or an undelivered segment breaks that.
        fulfilled = (
            watched_count >= order.paid_segments
            and owed_count == 0
            and not undelivered_non_backorder
        )

        settlement = {
            "order_id": order_id,
            "customer": order.customer,
            "paid_segments": order.paid_segments,
            "paid": order.paid,
            "viewed": [s.segment_id for s in viewed],
            "newly_delivered_in_settlement": [],  # prior deliveries are never re-counted
            "backorders": [b.to_dict() for b in backorders],
            "undelivered": undelivered_non_backorder,
            "watched_count": watched_count,
            "owed_count": owed_count,
            "fulfilled": fulfilled,
            "full_show_counted": fulfilled,
            "suspension_id": suspension_id,
        }
        order.settlement = settlement
        order.state = "closed"
        return settlement

    # -- back-order redemption after restore --

    def redeem_backorder(
        self,
        order_id: str,
        segment_id: str,
        *,
        cabinet: Cabinet,
        screening_id: str | None = None,
    ) -> dict[str, Any]:
        order = self.get_order(order_id)
        seg = order.segment(segment_id)
        if seg.backorder is None:
            raise InvalidIssuanceState(f"segment {segment_id} has no back-order to redeem")
        if seg.backorder.redeemed:
            raise InvalidIssuanceState(
                f"back-order {seg.backorder.backorder_id} is already redeemed"
            )

        self.office.check_current(seg.credential)
        revoked = self.office.revoked_hits(seg.credential)
        if revoked:
            raise DeliveryBlockedError(
                f"segment {segment_id} still uses revoked strokes {revoked}; cannot redeem"
            )
        if not cabinet.can_view(seg.credential):
            return {
                "order_id": order_id,
                "segment_id": segment_id,
                "delivered": False,
                "stopped": True,
                "reason": "cabinet_not_viewable",
            }

        # Redeem on a separate make-up screening, so it does not reopen the
        # original arrangement's seal window.
        reuse_screening = screening_id or (order.screening_id + ":makeup")
        self.seals.cut(
            hall_id=order.hall.hall_id,
            segment_id=segment_id,
            screening_id=reuse_screening,
            credential_id=seg.credential.credential_id,
            kind=seg.kind,
        )
        image = self.studio.get_lock(seg.lock_id)["canvas"]["matrix"]
        self.seals.start(
            hall_id=order.hall.hall_id,
            segment_id=segment_id,
            screening_id=reuse_screening,
        )
        seg.delivered = True
        seg.viewed = True
        seg.viewed_epoch = self._tick()
        slip = cabinet.record_slip(
            customer=order.customer,
            order_id=order_id,
            segment_id=segment_id,
            image=image,
            decision=None,
        )
        seg.backorder.redeemed = True
        seg.backorder.redeemed_epoch = self._tick()
        seg.backorder.slip_id = slip.slip_id
        return {
            "order_id": order_id,
            "segment_id": segment_id,
            "backorder_id": seg.backorder.backorder_id,
            "delivered": True,
            "viewed": True,
            "slip_id": slip.slip_id,
            "image": image,
            "screening_id": reuse_screening,
            "note": "redeemed as a separate make-up item; the original order stays closed",
        }

    def backorder(self, backorder_id: str) -> BackOrder:
        try:
            return self._backorders[backorder_id]
        except KeyError as exc:
            raise UnknownItemError(f"unknown back-order {backorder_id!r}") from exc
