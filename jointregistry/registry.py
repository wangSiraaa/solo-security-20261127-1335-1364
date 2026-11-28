"""Joint registry orchestration.

Wraps the two policy reviewers with the cross-cutting rules that belong to
the registry itself:

* one customer selects exactly one policy per order;
* a renewal must come with a fresh evidence batch — the one unchanged
  configuration can never be renewed forever on its own;
* temporary certificates only mark practice checkpoints;
* fields from two configurations may never be combined into one proof;
* a failed same-source order is reissued to the still-valid backup while the
  original receipt is kept on record;
* outputs are machine-readable manifests, and the dual-witness manifest
  discloses receipts only, never the customer's full review dossier.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Optional

from .intervals import Interval
from .model import (
    LongCert,
    Receipt,
    ReviewDecision,
    ReviewRequest,
    Route,
    Status,
    TempCert,
)
from .policy import DualWitnessReviewer, InspectorReviewer, _serial
from .store import RecordStore


class StitchAttemptError(ValueError):
    """Raised when a caller tries to combine two profiles into one proof."""


class Registry:
    def __init__(self, store: RecordStore):
        self.store = store
        self.dual = DualWitnessReviewer(store)
        self.inspector = InspectorReviewer(store)
        self.decisions: list[ReviewDecision] = []
        self.certs: dict[str, LongCert] = {}
        self.practice_certs: list[TempCert] = []
        self._cert_batch: dict[str, str] = {}
        self._superseded: set[str] = set()

    # ---- core review ---------------------------------------------------

    def review(self, request: ReviewRequest) -> list[ReviewDecision]:
        reviewer = self.dual if request.route is Route.DUAL_WITNESS else self.inspector
        decisions = reviewer.review(request)
        for d in decisions:
            self.decisions.append(d)
            if d.cert is not None:
                self.certs[d.cert.serial] = d.cert
                self._cert_batch[d.cert.serial] = request.evidence_batch
        return decisions

    def renew(self, previous_serial: str, request: ReviewRequest) -> list[ReviewDecision]:
        """Renew an existing cert: fresh evidence batch is mandatory."""
        previous = self.certs.get(previous_serial)
        if previous is None:
            raise KeyError(f"unknown previous certificate: {previous_serial}")
        old_batch = self._cert_batch[previous_serial]
        fresh = [
            r for r in self.store.receipts_for(request.point, request.evidence_batch)
            if r.covers.intersect(request.window) is not None
        ]
        if request.evidence_batch == old_batch or not fresh:
            hold = ReviewDecision(
                order_id=request.order_id, point=request.point,
                route=request.route, status=Status.DENIED,
                segment=request.window,
                reason="STALE_EVIDENCE: 不能凭唯一没变过的配置永久续发，须有新批次证据",
                profile=previous.profile,
            )
            self.decisions.append(hold)
            return [hold]
        return self.review(request)

    # ---- practice-only temporary certificates -------------------------

    def issue_practice_token(self, point: str, window: Interval) -> TempCert:
        if not self.store.known_point(point):
            raise StitchAttemptError(f"unknown point {point}")
        token = TempCert(
            serial=_serial("TEMP", point, window),
            point=point,
            valid=window,
        )
        self.practice_certs.append(token)
        return token

    # ---- explicit stitching guard -------------------------------------

    def prohibit_combined_proof(self, request: ReviewRequest,
                                profile_a: str, profile_b: str) -> ReviewDecision:
        """Refuse an order that would weld two profiles' fields together."""
        if profile_a == profile_b:
            raise StitchAttemptError("a combined proof needs two distinct profiles")
        for unit in (profile_a, profile_b):
            if self.store.profile_or_none(unit) is None:
                raise StitchAttemptError(f"unknown profile {unit}")
        decision = ReviewDecision(
            order_id=request.order_id, point=request.point,
            route=request.route, status=Status.DENIED,
            segment=request.window,
            reason=f"STITCHED: 配置 {profile_a} 与 {profile_b} 的字段不能拼成一份假想证明",
        )
        self.decisions.append(decision)
        return decision

    # ---- same-source failure: reissue to backup -----------------------

    def reissue_to_backup(self, order_id: str, failed_point: str,
                          backup_point: str, route: Route,
                          window: Interval, batch: str,
                          original_order_id: str) -> list[ReviewDecision]:
        """Move a failed long order to a still-valid backup machine.

        The original receipt stays on the record; only the new cert carries
        the supersede reference.
        """
        backup_request = ReviewRequest(
            order_id=order_id,
            point=backup_point,
            window=window,
            route=route,
            evidence_batch=batch,
        )
        decisions = self.review(backup_request)
        reissued: list[ReviewDecision] = []
        for d in decisions:
            if d.status is Status.ISSUED and d.cert is not None:
                new_cert = LongCert(
                    serial=d.cert.serial + "-R",
                    point=d.cert.point,
                    profile=d.cert.profile,
                    valid=d.cert.valid,
                    route=d.cert.route,
                    audit_id=d.cert.audit_id,
                    evidence_ids=d.cert.evidence_ids,
                    supersedes=original_order_id,
                )
                self.certs.pop(d.cert.serial, None)
                self.certs[new_cert.serial] = new_cert
                self._cert_batch[new_cert.serial] = batch
                self._superseded.add(original_order_id)
                reissued.append(ReviewDecision(
                    order_id=d.order_id, point=d.point, route=d.route,
                    status=Status.REISSUED, segment=d.segment,
                    reason=(f"BACKUP_REISSUE: {failed_point} 独立见证为同源回执，"
                            f"本期长约改发仍有效的备机 {backup_point}；原回执保留在案"),
                    profile=d.profile, cert=new_cert, range_proof=d.range_proof,
                ))
            else:
                reissued.append(d)
        # The reissued rulings replace the raw review rulings for this order.
        reissue_ids = {d.order_id for d in reissued}
        self.decisions = [
            d for d in self.decisions if d.order_id not in reissue_ids
        ]
        self.decisions.extend(reissued)
        return reissued

    # ---- cert lookup used by the entrance side ------------------------

    def active_certs_for(self, point: str) -> list[LongCert]:
        return [
            c for c in self.certs.values()
            if c.point == point and c.supersedes is None
        ]

    def cert_covers(self, point: str, window: Interval) -> Optional[LongCert]:
        """Return a long cert covering the whole window, or None.

        Practice temp certs are deliberately invisible here.
        """
        for cert in self.active_certs_for(point):
            if cert.covers_slot(window):
                return cert
        return None

    # ---- machine-readable manifests -----------------------------------

    def issuance_manifest(self) -> dict:
        dual_entries, inspector_entries = [], []
        for d in self.decisions:
            entry = d.to_jsonable()
            if d.route is Route.DUAL_WITNESS:
                # Minimal disclosure: receipts and unit numbers only.
                entry["disclosure"] = "receipts_only"
                dual_entries.append(entry)
            else:
                entry["disclosure"] = "scope_proof_and_audit_id"
                inspector_entries.append(entry)
        return {
            "schema": "joint-registry/issuance-manifest/v1",
            "issued_certs": [c.to_jsonable() for c in self.certs.values()],
            "superseded_orders": sorted(self._superseded),
            "practice_tokens": [t.to_jsonable() for t in self.practice_certs],
            "dual_witness_orders": dual_entries,
            "inspector_orders": inspector_entries,
        }

    def write_manifest(self, path: str | Path) -> None:
        Path(path).write_text(
            json.dumps(self.issuance_manifest(), ensure_ascii=False, indent=2)
        )
