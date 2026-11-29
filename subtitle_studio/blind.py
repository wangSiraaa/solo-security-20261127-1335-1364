"""Source-blind review production built on the real FontStudio lock/readback path.

The anonymous work ticket produced here never contains a package name, package
id, content hash, admission id, or lock id.  It is derived from (and commits to)
a page that was *actually locked and read back* by the real ``FontStudio``
simulator, so the proof handed out with the ticket is a real grid page rather
than a synthesised one.

Adopted design: **source-blind sealed candidate piece** (the "language society
produces a self-verifying, source-free candidate piece" alternative).  At
production time the source side seals a source-free candidate set plus a
commitment to the exact locked page.  After hand-over the leader and the source
society cannot look the source back up from the piece; every later routing
decision is made against the frozen candidate set and the leader's private
avoidance book, never against a re-derived source.

Why this design covers the required cases
-----------------------------------------
* same drawing, different source
    The seal's selection band is drawn from the *drawing* commitment and an
    instance salt, never from the source.  Two houses that lock the same page
    therefore get the same candidate-set shape, and their public proofs are
    byte-identical.  A prober cannot tell the two tickets apart by content.
* reassignment / stoppage
    The candidate set is frozen when the piece is signed.  A reviewer who is
    not in the set cannot take the order; a reviewer removed by rotation cannot
    deliver even with an earlier signature.  To admit a newcomer the source
    side must re-sign a *new* sealed piece (new fingerprint); a leader cannot
    widen the set on their own.
* one-by-one probing of avoidance answers
    The reviewer-facing query is token-gated to the reviewer's own seat and
    returns a constant envelope.  It never reports a conflict wall, a source,
    or another reviewer's answer.  Submitting under another name (or with a
    forged/absent token) yields the same opaque reply.  Conflict decisions are
    applied silently on the leader side at delivery time.
* old signature onto a same-appearance new edition
    The seal commits to the *production identity* (package revision + profile +
    canvas), not only the pixel matrix.  A different edition that draws the
    same picture still fails the archival gate, so an old signature cannot be
    registered onto a new page.

Evidence retention is bounded by ``retain_generations``: only the last few
deliveries are kept, while the seal (the assignment basis) and the accepted
return receipt are retained as the minimum evidence of the routing decision.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterable
import secrets

from .canonical import canonical_hash
from .errors import StudioError
from .studio import FontStudio


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _rand(prefix: str) -> str:
    return prefix + secrets.token_hex(10)


def _matrix_hash(matrix: list[list[int]]) -> str:
    return canonical_hash({"matrix": matrix})


def _commitment(value: Any) -> str:
    return canonical_hash(value)


class BlindReviewError(StudioError):
    """Base error for the blind-review production flow."""


class SealTamperedError(BlindReviewError):
    def __init__(self, work_order_id: str):
        super().__init__(
            f"sealed work order {work_order_id!r} failed integrity verification"
        )


# --------------------------------------------------------------------------- #
# policy / ledger records
# --------------------------------------------------------------------------- #


@dataclass
class BlindPolicy:
    """Leader/source-side policy.  Never placed in a public ticket."""

    # The single authorised work line and its one shared authorised wording.
    work_line: str = "review-line-1"
    authorized_wording: str = "authorized-review-wording/v1"
    shifts: tuple[str, ...] = ("A", "B")

    # Rotation equipment: reviewer -> shift.
    reviewer_shift: dict[str, str] = field(default_factory=dict)

    # Avoidance book: source_key -> reviewers that must not take that source.
    conflicts: dict[str, set[str]] = field(default_factory=dict)

    # Seat credentials.  A reviewer may only query their own seat with the
    # matching token; the leader and the source-side officer each have theirs.
    seat_tokens: dict[str, str] = field(default_factory=dict)
    leader_seat: str = "leader"
    leader_token: str = ""
    source_officer_seat: str = "avoidance-officer"
    source_officer_token: str = ""
    scheduling_seat: str = "scheduler"
    scheduling_token: str = ""
    # Kept for evidence-bounding: max deliveries retained per order.
    retain_generations: int = 2

    def conflict_book_digest(self, source_key: str) -> str:
        return canonical_hash(
            {"book": sorted(self.conflicts.get(source_key, set()))}
        )


@dataclass
class WorkOrder:
    """Private leader-side record.  Never handed to a reviewer."""

    work_order_id: str
    ticket_id: str
    source_key: str
    locked_page: dict[str, Any]  # sanitized readback (no lock id / package)
    locked_matrix: list[list[int]]
    presentable: dict[str, dict[str, Any]]  # range_id -> sanitized readback
    presentable_ranges: dict[str, str]
    production: dict[str, Any]
    batch_id: str
    state: str = "produced"
    sealed: dict[str, Any] | None = None
    receipts: list[dict[str, Any]] = field(default_factory=list)
    delivered: list[dict[str, Any]] = field(default_factory=list)
    revoked_reviewers: set[str] = field(default_factory=set)
    refused_reviewers: set[str] = field(default_factory=set)
    pending_reason: dict[str, Any] | None = None
    delegated_basis: dict[str, Any] | None = None
    delegation_locked: bool = False
    history: list[dict[str, Any]] = field(default_factory=list)


class BlindReviewDesk:
    """Leader-side desk wrapping one real FontStudio instance."""

    def __init__(self, studio: FontStudio, policy: BlindPolicy | None = None):
        self.studio = studio
        self.policy = policy or BlindPolicy()
        self._orders: dict[str, WorkOrder] = {}
        # drawing commitment -> work order ids sharing that exact drawing.
        self._drawing_groups: dict[str, list[str]] = {}
        # Instance-scoped salt used for a source-free candidate band.
        self._seal_salt = secrets.token_hex(16)

    # ------------------------------------------------------------------ #
    # component 1: produce a blind work order from a locked + readback page
    # ------------------------------------------------------------------ #

    def produce_work_order(
        self,
        *,
        package_id: str,
        text: str,
        line_width: int = 16,
        font_size: int = 5,
        mode: str = "live",
        presentable_ranges: dict[str, str] | None = None,
        batch_id: str | None = None,
    ) -> dict[str, Any]:
        """Lock a real page, read it back, and cut a source-free work ticket.

        Returns the *public* ticket; the source binding and sealed material stay
        on this leader-side desk.
        """

        lock = self.studio.lock_layout(
            text,
            package_id=package_id,
            line_width=line_width,
            font_size=font_size,
            mode=mode,
        )
        readback = self.studio.read_canvas(lock["lock_id"])
        page_len = len(text)

        presentable: dict[str, dict[str, Any]] = {
            "page": self._sanitize_readback(readback)
        }
        ranges: dict[str, str] = {"page": text}
        for range_id, spec in (presentable_ranges or {}).items():
            # A range may be narrowed by a real profile (line_width/font_size)
            # or be a literal substring of the locked page.
            if isinstance(spec, dict):
                r_text = spec.get("text", text)
                r_width = int(spec.get("line_width", line_width))
                r_font = int(spec.get("font_size", font_size))
                if r_text not in text and r_text != text:
                    raise BlindReviewError(
                        f"presentable range {range_id!r} is not part of the locked page"
                    )
                sub_lock = self.studio.lock_layout(
                    r_text,
                    package_id=package_id,
                    line_width=r_width,
                    font_size=r_font,
                    mode=mode,
                )
                presentable[range_id] = self._sanitize_readback(
                    self.studio.read_canvas(sub_lock["lock_id"])
                )
                ranges[range_id] = r_text
            else:
                r_text = str(spec)
                if r_text != text and r_text not in text:
                    raise BlindReviewError(
                        f"presentable range {range_id!r} is not part of the locked page"
                    )
                if r_text == text:
                    presentable[range_id] = self._sanitize_readback(readback)
                else:
                    sub_lock = self.studio.lock_layout(
                        r_text,
                        package_id=package_id,
                        line_width=line_width,
                        font_size=font_size,
                        mode=mode,
                    )
                    presentable[range_id] = self._sanitize_readback(
                        self.studio.read_canvas(sub_lock["lock_id"])
                    )
                ranges[range_id] = r_text

        # The production identity binds the edition, not just the pixels.  A
        # different edition drawing the same appearance still differs here.
        production = {
            "text": text,
            "text_length": page_len,
            "line_width": line_width,
            "font_size": font_size,
            "mode": mode,
            "package_id": package_id,
            "package_hash": lock["package_hash"],
            "locked_page_hash": canonical_hash(
                {
                    "package_hash": lock["package_hash"],
                    "profile": lock["profile"],
                    "canvas": lock["canvas"],
                }
            ),
        }

        order = WorkOrder(
            work_order_id=_rand("wo_"),
            ticket_id=_rand("wtk_"),
            source_key=package_id,
            locked_page=self._sanitize_readback(readback),
            locked_matrix=readback.matrix,
            presentable=presentable,
            presentable_ranges=ranges,
            production=production,
            batch_id=batch_id or _rand("batch_"),
        )
        order.history.append({"event": "produced"})
        self._orders[order.work_order_id] = order
        return self._public_ticket(order)

    def _sanitize_readback(self, readback: Any) -> dict[str, Any]:
        # Drop lock_id: it is content derived and could look up another package.
        return {
            "width": readback.width,
            "height": readback.height,
            "matrix": [row[:] for row in readback.matrix],
            "ascii": readback.ascii_art,
            "canvas": readback.unicode_art,
            "filled_cells": readback.filled_cells,
        }

    def _public_ticket(self, order: WorkOrder) -> dict[str, Any]:
        return {
            "schema": "blind-review-ticket/1",
            "work_order_id": order.work_order_id,
            "ticket_id": order.ticket_id,
            "batch_id": order.batch_id,
            "state": order.state,
            "presentable_range_ids": sorted(order.presentable),
            "presentable_proof": {
                rid: self._proof_only(order.presentable[rid])
                for rid in sorted(order.presentable)
            },
            "sealed_method": "source_blind_sealed_candidate_piece",
        }

    def _proof_only(self, proof: dict[str, Any]) -> dict[str, Any]:
        return {
            "width": proof["width"],
            "height": proof["height"],
            "matrix": [row[:] for row in proof["matrix"]],
            "ascii": proof["ascii"],
            "canvas": proof["canvas"],
            "filled_cells": proof["filled_cells"],
        }

    # ------------------------------------------------------------------ #
    # component 2: seal (freeze a source-free candidate set + page commitment)
    # ------------------------------------------------------------------ #

    def seal_work_order(
        self,
        work_order_id: str,
        *,
        active_shift: str | None = None,
        candidate_pool: Iterable[str] | None = None,
        sealed_selection: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Freeze the routing basis.  The selection is source-free by construction."""

        order = self._orders[work_order_id]
        pool = list(candidate_pool or self.policy.reviewer_shift.keys())
        if not pool:
            raise BlindReviewError("no reviewers available to seal a candidate set")

        selection = sealed_selection or self._sealed_select(order, pool)
        frozen = sorted({r for r in selection.get("sealed_candidate_ids", []) if r in pool})
        if not frozen:
            frozen = sorted(pool[: max(1, min(2, len(pool)))])

        seal = {
            "schema": "blind-review-seal/1",
            "work_order_id": work_order_id,
            "ticket_id": order.ticket_id,
            # Format is "sealed-page:v1:<matrix hash>", so the stored value
            # does not itself carry a package name and cannot be searched back
            # to another package's lock.
            "locked_page_commitment": "sealed-page:v1:" + _matrix_hash(order.locked_matrix),
            "presentable_commitments": {
                rid: "sealed-proof:v1:" + _matrix_hash(proof["matrix"])
                for rid, proof in sorted(order.presentable.items())
            },
            # Edition-level commitment; distinguishes same-appearance editions.
            "production_commitment": _commitment(order.production["locked_page_hash"]),
            "sealed_candidate_ids": frozen,
            "selection": {
                "band": selection.get("band", "drawing-salt"),
                "basis_version": selection.get("basis_version", "v1"),
                "drawing_only": True,
            },
            "active_shift_at_seal": active_shift,
            "eligibility_policy": {
                "require_current_locked_page": True,
                "require_active_shift": True,
                "require_no_avoidance_conflict": True,
            },
            "resealed_by": None,
        }
        seal["seal_fingerprint"] = self._seal_fingerprint(seal)

        order.sealed = seal
        order.state = "sealed"
        order.history.append({"event": "sealed", "frozen": frozen})
        self._drawing_groups.setdefault(
            seal["locked_page_commitment"], []
        ).append(work_order_id)
        return dict(seal)

    def _sealed_select(self, order: WorkOrder, pool: list[str]) -> dict[str, Any]:
        # Source-free: only the (anonymous) drawing commitment and the
        # instance salt drive the band.  Two sources with the same drawing get
        # the same band membership, which is exactly the blindness property.
        digest = canonical_hash(
            {"drawing": _matrix_hash(order.locked_matrix), "salt": self._seal_salt}
        )
        ranked = sorted(pool, key=lambda r: canonical_hash({"r": r, "d": digest}))
        size = max(1, min(len(ranked), 2 + (int(digest[:2], 16) % 2)))
        return {
            "sealed_candidate_ids": ranked[:size],
            "band": f"band-{digest[:6]}",
            "basis_version": "drawing-salt-v1",
        }

    def _seal_fingerprint(self, seal: dict[str, Any]) -> str:
        body = {k: v for k, v in seal.items() if k != "seal_fingerprint"}
        return _commitment(body)

    def _revision_fingerprint(self, order: WorkOrder) -> str | None:
        """The fingerprint a signed return must match for this order.

        In the sealed design it is the seal fingerprint; in the delegated
        design there is no seal, so the officer-witness commitment serves as
        the revision the reviewer signs against.
        """

        if order.sealed is not None:
            return order.sealed["seal_fingerprint"]
        if order.delegated_basis is not None:
            return order.delegated_basis["officer_witness"]
        return None

    def verify_seal(self, seal: dict[str, Any]) -> bool:
        if seal.get("seal_fingerprint") != self._seal_fingerprint(seal):
            raise SealTamperedError(seal.get("work_order_id", "?"))
        order = self._orders.get(seal.get("work_order_id"))
        if order is None:
            raise SealTamperedError(seal.get("work_order_id", "?"))
        if seal["locked_page_commitment"] != "sealed-page:v1:" + _matrix_hash(
            order.locked_matrix
        ):
            raise SealTamperedError(order.work_order_id)
        if seal["production_commitment"] != _commitment(
            order.production["locked_page_hash"]
        ):
            raise SealTamperedError(order.work_order_id)
        return True

    def reseal_work_order(
        self,
        work_order_id: str,
        *,
        source_officer_token: str,
        added_candidates: Iterable[str],
        active_shift: str | None = None,
    ) -> dict[str, Any]:
        """Admit newcomers by re-signing a new sealed piece.

        Only the source-side avoidance officer may re-sign, because adding a
        seat changes who may see the drawing and must be re-checked against the
        source.  The old signature is bound to the old fingerprint and stops
        delivering.
        """

        if not source_officer_token or source_officer_token != self.policy.source_officer_token:
            raise BlindReviewError("only the source-side avoidance officer may reseal")
        order = self._orders[work_order_id]
        if order.sealed is None:
            raise BlindReviewError("work order has not been sealed")
        self.verify_seal(order.sealed)

        frozen = sorted(set(order.sealed["sealed_candidate_ids"]) | set(added_candidates))
        seal = dict(order.sealed)
        seal["sealed_candidate_ids"] = frozen
        seal["active_shift_at_seal"] = active_shift
        seal["resealed_by"] = self.policy.source_officer_seat
        seal["seal_fingerprint"] = self._seal_fingerprint(
            {k: v for k, v in seal.items() if k != "seal_fingerprint"}
        )
        order.sealed = seal
        order.history.append(
            {"event": "resealed", "by": self.policy.source_officer_seat, "frozen": frozen}
        )
        # Newcomers can take from this new fingerprint onward only.
        return dict(seal)

    # ------------------------------------------------------------------ #
    # component 3: refusal / avoidance book (leader side)
    # ------------------------------------------------------------------ #

    def set_conflict(self, source_key: str, reviewer_id: str, conflicted: bool = True) -> None:
        book = self.policy.conflicts.setdefault(source_key, set())
        if conflicted:
            book.add(reviewer_id)
        else:
            book.discard(reviewer_id)

    def set_reviewer_shift(self, reviewer_id: str, shift: str) -> None:
        self.policy.reviewer_shift[reviewer_id] = shift

    def set_seat_token(self, reviewer_id: str, token: str) -> None:
        self.policy.seat_tokens[reviewer_id] = token

    def is_available(self, reviewer_id: str, active_shift: str | None) -> bool:
        if active_shift is None:
            return True
        return self.policy.reviewer_shift.get(reviewer_id) == active_shift

    def _refused(self, order: WorkOrder, reviewer_id: str) -> bool:
        return reviewer_id in order.refused_reviewers

    # ------------------------------------------------------------------ #
    # component 4: leader-side eligibility (source-aware, private)
    # ------------------------------------------------------------------ #

    def assess_eligibility(
        self,
        work_order_id: str,
        reviewer_id: str,
        *,
        active_shift: str | None = None,
    ) -> dict[str, Any]:
        """Full eligibility verdict.  Leader-side only; uses source + book."""

        order = self._orders[work_order_id]
        reasons: list[str] = []

        if order.delegated_basis is not None and order.delegation_locked:
            # Alternate delegated-officer design: routing is governed by the
            # officer's frozen basis, not a re-derived candidate set.
            if not self._delegated_eligible(order, reviewer_id):
                reasons.append("outside_officer_basis")
        elif order.sealed is None:
            reasons.append("not_sealed")
        else:
            self.verify_seal(order.sealed)
            if reviewer_id not in order.sealed["sealed_candidate_ids"]:
                reasons.append("outside_sealed_candidate_set")

        if reviewer_id in order.revoked_reviewers:
            reasons.append("assignment_revoked_by_rotation")
        if self._refused(order, reviewer_id):
            reasons.append("reviewer_refused")
        if reviewer_id in self.policy.conflicts.get(order.source_key, set()):
            reasons.append("avoidance_conflict")
        if not self.is_available(reviewer_id, active_shift):
            reasons.append("not_on_active_shift")

        return {
            "work_order_id": work_order_id,
            "reviewer_id": reviewer_id,
            "eligible": not reasons,
            "reasons": reasons,
            "_source_key": order.source_key,
        }

    def can_take(self, work_order_id: str, reviewer_id: str, *, active_shift: str | None = None) -> bool:
        return self.assess_eligibility(
            work_order_id, reviewer_id, active_shift=active_shift
        )["eligible"]

    # ------------------------------------------------------------------ #
    # component 5: reviewer-facing query (token-gated, anti-enumeration)
    # ------------------------------------------------------------------ #

    _OPAQUE_QUERY: dict[str, Any] = {
        "schema": "blind-review-query/1",
        "status": "not_available",
        "seat": "not_present",
        "delivery": "withheld",
        "policy_class": "sealed-eligibility-v1",
    }

    _OPAQUE_RETURN: dict[str, Any] = {
        "schema": "blind-review-return-ack/1",
        "state": "not_available",
        "ref": "ack_opaque",
    }

    def public_eligibility_query(
        self,
        ticket_id: str,
        reviewer_id: str,
        *,
        token: str | None = None,
        active_shift: str | None = None,
    ) -> dict[str, Any]:
        """What a reviewer may learn about their own seat on a ticket.

        * Token-gated to the reviewer's own seat.  A missing or mismatched
          token, or an unknown reviewer, returns one constant opaque envelope,
          so a prober cannot distinguish sources by re-submitting names.
        * The envelope never reports a conflict wall, a source, or another
          reviewer's answer.  It distinguishes only sealed-set presence and
          current shift availability, which are source-independent for two
          tickets that share a drawing.
        """

        order = self._find_by_ticket(ticket_id)  # validates the ticket exists
        expected = self.policy.seat_tokens.get(reviewer_id)
        if expected is None or token is None or token != expected:
            return dict(self._OPAQUE_QUERY)

        in_set = bool(
            order.sealed and reviewer_id in order.sealed["sealed_candidate_ids"]
        )
        present = in_set and self.is_available(reviewer_id, active_shift)
        return {
            "schema": "blind-review-query/1",
            "status": "eligible" if present else "not_eligible",
            "seat": "present" if present else "not_present",
            "delivery": "available" if present else "withheld",
            "policy_class": "sealed-eligibility-v1",
        }

    def _find_by_ticket(self, ticket_id: str) -> WorkOrder:
        # Accept either the public ticket id or the leader-side work order id.
        for order in self._orders.values():
            if order.ticket_id == ticket_id or order.work_order_id == ticket_id:
                return order
        raise BlindReviewError(f"unknown ticket {ticket_id!r}")

    # ------------------------------------------------------------------ #
    # component 6: signed return -> delivery
    # ------------------------------------------------------------------ #

    def submit_return(
        self,
        ticket_id: str,
        reviewer_id: str,
        *,
        seal_fingerprint: str,
        token: str | None = None,
        page_range: str = "page",
        active_shift: str | None = None,
    ) -> dict[str, Any]:
        """Record a signed return.  Returns a source-free acknowledgement.

        The return must be authenticated by the reviewer's own seat token.
        Without it, the reply is the one constant opaque envelope: a prober
        cannot test names one by one to recover another seat's avoidance
        answer (and thus the source).
        """

        order = self._find_by_ticket(ticket_id)

        expected = self.policy.seat_tokens.get(reviewer_id)
        if expected is None or token is None or token != expected:
            # Constant, source-free; nothing about the source or conflicts is
            # recorded or revealed.  Checked before the sealed-state gate so an
            # outsider cannot distinguish a sealed order from an unsealed one.
            return self._OPAQUE_RETURN

        if order.sealed is None and order.delegated_basis is None:
            raise BlindReviewError("work order has not been sealed or delegated")

        # Wrong revision: the return is bound to a different sealed piece (or,
        # in the delegated design, a different officer basis).
        if seal_fingerprint != self._revision_fingerprint(order):
            internal = {
                "reviewer_id": reviewer_id,
                "state": "rejected",
                "reason_class": "wrong_revision",
                "page_range": page_range,
                "seal_fingerprint": seal_fingerprint,
            }
            order.receipts.append(internal)
            order.pending_reason = {
                "reason_class": "wrong_revision",
                "work_order_id": order.work_order_id,
                "reviewer_id": reviewer_id,
            }
            order.state = "return_rejected"
            order.history.append({"event": "return_rejected", "reason": "wrong_revision"})
            return self._ack(ticket_id, reviewer_id, "rejected")

        if order.sealed is not None:
            self.verify_seal(order.sealed)
        verdict = self.assess_eligibility(
            order.work_order_id, reviewer_id, active_shift=active_shift
        )
        internal = {
            "reviewer_id": reviewer_id,
            "state": "accepted" if verdict["eligible"] else "rejected",
            "reason_class": "accepted" if verdict["eligible"] else (verdict["reasons"][0] if verdict["reasons"] else "not_accepted"),
            "reasons": verdict["reasons"],
            "page_range": page_range,
            "seal_fingerprint": seal_fingerprint,
        }
        order.receipts.append(internal)
        order.history.append(
            {"event": "return", "reviewer": reviewer_id, "state": internal["state"]}
        )
        if not verdict["eligible"]:
            order.pending_reason = {
                "reason_class": internal["reason_class"],
                "reasons": verdict["reasons"],
                "work_order_id": order.work_order_id,
                "reviewer_id": reviewer_id,
            }
            order.state = "return_rejected"
            return self._ack(ticket_id, reviewer_id, "rejected")
        order.state = "return_accepted"
        return self._ack(ticket_id, reviewer_id, "accepted")

    def _ack(self, ticket_id: str, reviewer_id: str, state: str) -> dict[str, Any]:
        # Source-free: no reasons, no conflict detail, no source.
        return {
            "schema": "blind-review-return-ack/1",
            "ticket_id": ticket_id,
            "state": state,
            "ref": "ack_" + _commitment({"t": ticket_id, "r": reviewer_id})[:12],
        }

    def deliver_to_leader(
        self,
        ticket_id: str,
        reviewer_id: str,
        *,
        active_shift: str | None = None,
        current_production: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Deliver the exact correction to the leader.

        The leader cannot mint a correction: there must be a real accepted
        return receipt.  Hidden gates (revocation, stale page, conflict) turn
        into inspectable non-delivery states rather than leaking to reviewers.
        """

        order = self._find_by_ticket(ticket_id)
        accepted = [
            r
            for r in order.receipts
            if r["reviewer_id"] == reviewer_id and r["state"] == "accepted"
        ]
        if not accepted:
            return self._blocked(order, "not_accepted")

        if reviewer_id in order.revoked_reviewers:
            return self._blocked(order, "assignment_revoked_by_rotation")

        if current_production is not None and not self._same_production(
            order.production, current_production
        ):
            return self._blocked(order, "stale_locked_page")

        verdict = self.assess_eligibility(
            order.work_order_id, reviewer_id, active_shift=active_shift
        )
        if not verdict["eligible"]:
            return self._blocked(order, verdict["reasons"][0])

        correction = self._correction(order, accepted[-1]["page_range"])
        delivery = {
            "schema": "blind-review-delivery/1",
            "work_order_id": order.work_order_id,
            "ticket_id": order.ticket_id,
            "reviewer_id": reviewer_id,
            "from_receipt": accepted[-1],
            "correction": correction,
            "delivered": True,
            "state": "delivered",
        }
        order.delivered.append(delivery)
        order.state = "delivered"
        order.pending_reason = None
        excess = len(order.delivered) - self.policy.retain_generations
        if excess > 0:
            del order.delivered[:excess]
        self._prune_evidence(order)
        return delivery

    def _prune_evidence(self, order: WorkOrder) -> None:
        """Bound retained private material to the minimum necessary evidence.

        The seal / officer basis (the routing basis) and the accepted receipt
        backing the current delivery are the necessary evidence.  Older
        receipts, refusals and history entries beyond the retention window are
        dropped so the desk does not accumulate unbounded private material.
        """

        keep = self.policy.retain_generations

        # Retain only the most recent accepted receipt; that is the evidence
        # the current delivery rests on.
        accepted = [r for r in order.receipts if r["state"] == "accepted"]
        if len(accepted) > 1:
            keep_accepted = accepted[-1]
            order.receipts = [
                r for r in order.receipts if r["state"] == "accepted" and r is keep_accepted
            ] + [r for r in order.receipts if r["state"] != "accepted"][-keep:]

        if len(order.receipts) > 4 * keep:
            order.receipts = order.receipts[-4 * keep:]
        if len(order.history) > 8 * keep:
            # Keep the sealing / reseal / officer-check events (the routing
            # basis) plus the tail; drop the middle noise.
            basis_events = {"sealed", "resealed", "officer_checked", "produced"}
            basis = [h for h in order.history if h.get("event") in basis_events]
            tail = order.history[-keep:]
            merged: list[dict[str, Any]] = []
            seen_ids: set[int] = set()
            for h in basis + tail:
                if id(h) not in seen_ids:
                    seen_ids.add(id(h))
                    merged.append(h)
            order.history = merged

    def _blocked(self, order: WorkOrder, reason_class: str) -> dict[str, Any]:
        order.pending_reason = {
            "reason_class": reason_class,
            "work_order_id": order.work_order_id,
        }
        order.state = "delivery_blocked"
        return {
            "delivered": False,
            "reason_class": reason_class,
            "work_order_id": order.work_order_id,
        }

    def _same_production(self, a: dict[str, Any], b: dict[str, Any]) -> bool:
        keys = (
            "text",
            "line_width",
            "font_size",
            "mode",
            "package_id",
            "package_hash",
            "locked_page_hash",
        )
        return all(a.get(k) == b.get(k) for k in keys)

    def current_production_of(self, work_order_id: str) -> dict[str, Any]:
        return dict(self._orders[work_order_id].production)

    def _correction(self, order: WorkOrder, page_range: str) -> dict[str, Any]:
        proof = order.presentable.get(page_range) or order.presentable["page"]
        return {
            "page_range": page_range,
            "matrix": [row[:] for row in proof["matrix"]],
            "ascii": proof["ascii"],
            "canvas": proof["canvas"],
            "filled_cells": proof["filled_cells"],
            "page_commitment": "sealed-proof:v1:" + _matrix_hash(proof["matrix"]),
        }

    # ------------------------------------------------------------------ #
    # component 7: revocation / stoppage
    # ------------------------------------------------------------------ #

    def rotate_out(self, work_order_id: str, reviewer_id: str) -> dict[str, Any]:
        order = self._orders[work_order_id]
        order.revoked_reviewers.add(reviewer_id)
        order.history.append({"event": "rotated_out", "reviewer": reviewer_id})
        return {
            "work_order_id": work_order_id,
            "reviewer_id": reviewer_id,
            "delegation": "removed",
        }

    # ------------------------------------------------------------------ #
    # component 8: leader-only pending reason
    # ------------------------------------------------------------------ #

    def leader_pending_reason(
        self, work_order_id: str, *, leader_token: str | None = None
    ) -> dict[str, Any]:
        """Only the authorised leader seat may read why an assignment is pending."""

        if not leader_token or leader_token != self.policy.leader_token:
            raise BlindReviewError("only the authorised leader seat may read pending reasons")
        order = self._orders[work_order_id]
        reason = order.pending_reason
        return {
            "work_order_id": work_order_id,
            "pending": order.state != "delivered",
            "reason_class": reason["reason_class"] if reason else "none_recorded",
            "reasons": (reason or {}).get("reasons", []),
            # Leader-side only: the source is visible here.
            "source_key": order.source_key,
        }

    # ------------------------------------------------------------------ #
    # introspection (leader-side / acceptance narrative)
    # ------------------------------------------------------------------ #

    def get_order(self, work_order_id: str) -> WorkOrder:
        return self._orders[work_order_id]

    def public_ticket(self, work_order_id: str) -> dict[str, Any]:
        return self._public_ticket(self._orders[work_order_id])

    def drawing_group(self, locked_page_commitment: str) -> list[str]:
        return list(self._drawing_groups.get(locked_page_commitment, []))

    # ------------------------------------------------------------------ #
    # alternate design: delegated, truly source-privileged avoidance officer
    # ------------------------------------------------------------------ #

    def delegate_officer_check(
        self,
        work_order_id: str,
        *,
        officer_token: str,
        candidate_ids: Iterable[str],
        active_shift: str | None = None,
    ) -> dict[str, Any]:
        """Alternate design: an authorised avoidance officer checks candidates.

        The leader hands a *current* candidate seat to an officer who is truly
        allowed to see the source.  The officer applies the avoidance book to
        the candidate set and returns only the *assignment basis* to the
        scheduling seat (``officer_basis``).  The officer's witness cannot be
        lent to an unauthorised reviewer: the basis is bound to the officer's
        verified identity and to the one candidate it was issued for.

        After this call the order's routing basis is frozen (no later widening
        of the candidate set except by a fresh ``delegate_officer_check``).
        """

        if not officer_token or officer_token != self.policy.source_officer_token:
            raise BlindReviewError("only a source-privileged avoidance officer may check")
        order = self._orders[work_order_id]
        candidates = sorted(set(candidate_ids))

        cleared: list[str] = []
        withheld: dict[str, str] = {}
        book = self.policy.conflicts.get(order.source_key, set())
        for rid in candidates:
            if rid in book:
                withheld[rid] = "avoidance_conflict"
            elif not self.is_available(rid, active_shift):
                withheld[rid] = "not_on_active_shift"
            else:
                cleared.append(rid)

        # The witness is the officer's proof for the *scheduling seat only*.
        # It contains the assignment basis (who may take, and why others may
        # not) but is sealed to the officer identity; it is not a source dump
        # and cannot be replayed by another reviewer.
        witness_body = {
            "work_order_id": work_order_id,
            "officer": self.policy.source_officer_seat,
            "candidate_ids": candidates,
            "cleared": cleared,
            "withheld": withheld,
            "active_shift": active_shift,
            "basis_version": "delegated-officer-v1",
        }
        witness = dict(witness_body)
        witness["officer_witness"] = _commitment(witness_body)

        order.delegated_basis = witness
        order.delegation_locked = True
        order.history.append(
            {"event": "officer_checked", "cleared": cleared, "withheld": list(withheld)}
        )
        return witness

    def verify_officer_witness(
        self, witness: dict[str, Any], *, scheduling_token: str
    ) -> bool:
        """Only the scheduling seat may consume an officer witness."""

        if not scheduling_token or scheduling_token != self.policy.scheduling_token:
            raise BlindReviewError("only the scheduling seat may read the officer basis")
        body = {k: v for k, v in witness.items() if k != "officer_witness"}
        if witness.get("officer_witness") != _commitment(body):
            raise BlindReviewError("officer witness is tampered")
        if witness.get("officer") != self.policy.source_officer_seat:
            raise BlindReviewError("officer witness is not from the authorised officer")
        order = self._orders.get(witness.get("work_order_id"))
        if order is None or order.delegated_basis != witness:
            raise BlindReviewError("officer witness does not match this assignment")
        return True

    def _delegated_eligible(self, order: WorkOrder, reviewer_id: str) -> bool:
        basis = order.delegated_basis
        if basis is None or not order.delegation_locked:
            return False
        return reviewer_id in basis["cleared"] and reviewer_id not in basis["withheld"]
