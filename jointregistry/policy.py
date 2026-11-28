"""The two customer-selectable review policies.

Both routes work entirely on in-memory records.  Neither route ever logs in,
probes, or contacts the configured points; a certificate is only as good as
the evidence that proves the identity configuration was actually enabled.
"""

from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha1
from typing import Optional

from .intervals import Interval, merge_intervals
from .model import (
    LongCert,
    Profile,
    RangeProof,
    Receipt,
    ReviewDecision,
    ReviewRequest,
    Route,
    Status,
)
from .store import RecordStore


def _serial(prefix: str, point: str, segment: Interval, *salt: str) -> str:
    digest = sha1("|".join([prefix, point, str(segment.as_pair()), *salt]).encode()).hexdigest()[:8]
    return f"LC-{prefix}-{point}-{segment.start:02d}{segment.end:02d}-{digest}"


def _segments(window: Interval, key_of) -> list[tuple[Interval, object]]:
    """Group consecutive integer slots sharing ``key_of(slot)``."""
    out: list[tuple[Interval, object]] = []
    run_start = window.start
    run_key = key_of(window.start)
    for t in range(window.start + 1, window.end):
        key = key_of(t)
        if key != run_key:
            out.append((Interval(run_start, t), run_key))
            run_start, run_key = t, key
    out.append((Interval(run_start, window.end), run_key))
    return out


@dataclass(frozen=True)
class _Validated:
    receipt: Receipt
    profile: Profile


class DualWitnessReviewer:
    """Route A: two independent responsible departments, intersection only.

    The registrar never needs a full copy of the customer's review dossier:
    it sees only the receipts.  A single receipt transferred to two desks
    stays one witness (same ``original`` source), so it can never form the
    required pair, and hazy-boundary machines are suspended rather than
    guessed at.
    """

    route = Route.DUAL_WITNESS

    def __init__(self, store: RecordStore):
        self.store = store

    def _validate(self, request: ReviewRequest) -> tuple[list[_Validated], list[Receipt]]:
        good: list[_Validated] = []
        orphan: list[Receipt] = []
        for r in self.store.receipts_for(request.point, request.evidence_batch):
            prof = self.store.profile_or_none(r.profile)
            overlap = r.covers.intersect(request.window)
            if prof is None or request.point not in prof.lines or overlap is None:
                orphan.append(r)
                continue
            if not prof.validity.is_empty and prof.validity.intersect(overlap) is None:
                orphan.append(r)  # receipt outside the configuration's own validity
                continue
            good.append(_Validated(r, prof))
        return good, orphan

    def review(self, request: ReviewRequest) -> list[ReviewDecision]:
        if not self.store.known_point(request.point):
            return [self._hold(request, request.window, Status.SUSPENDED,
                               "UNKNOWN_POINT: 产线标识未由业主目录登记")]

        good, orphan = self._validate(request)
        if not good:
            return [self._hold(request, request.window, Status.DENIED,
                               "ORPHAN_EVIDENCE: 回执指向的配置不存在或不覆盖该线，"
                               "两个配置的字段不得拼成假想证明")]

        # (department, source) pairs actually covering each slot, per profile.
        def slot_key(t: int) -> tuple[str, str]:
            per_profile: dict[str, set[tuple[str, str]]] = {}
            for v in good:
                if v.receipt.covers.start <= t < v.receipt.covers.end:
                    per_profile.setdefault(v.receipt.profile, set()).add(
                        (v.receipt.department, v.receipt.source)
                    )
            for profile, witnesses in per_profile.items():
                departments = {d for d, _ in witnesses}
                sources = {s for _, s in witnesses}
                if len(departments) >= 2 and len(sources) >= 2:
                    return ("PAIR", profile)
                if witnesses:
                    # One independent witness only.  Two receipts in two
                    # departments but sharing one source are a transferred
                    # copy, not a second witness.
                    if len(departments) >= 2 and len(sources) == 1:
                        return ("SAME_SOURCE", profile)
                    return ("SINGLE", profile)
            return ("NONE", "")

        decisions: list[ReviewDecision] = []
        for segment, (kind, profile) in _segments(request.window, slot_key):
            if kind == "PAIR":
                evidence = tuple(sorted({
                    v.receipt.receipt_id
                    for v in good
                    if v.receipt.profile == profile
                    and v.receipt.covers.intersect(segment) is not None
                }))
                cert = LongCert(
                    serial=_serial("DW", request.point, segment, profile),
                    point=request.point,
                    profile=profile,
                    valid=segment,
                    route=self.route,
                    evidence_ids=evidence,
                )
                decisions.append(ReviewDecision(
                    order_id=request.order_id, point=request.point,
                    route=self.route, status=Status.ISSUED, segment=segment,
                    reason="DUAL_WITNESS: 两个独立责任部门同段见到同一配置",
                    profile=profile, cert=cert,
                ))
            elif kind == "SAME_SOURCE":
                decisions.append(self._hold(
                    request, segment, Status.SUSPENDED,
                    "SAME_SOURCE: 同一份证据转送到两处不算独立见证，边界模糊不签长证",
                    profile=profile,
                ))
            elif kind == "SINGLE":
                decisions.append(self._hold(
                    request, segment, Status.SUSPENDED,
                    "BOUNDARY_HAZY: 仅单一责任部门见证，边界模糊不签长证",
                    profile=profile,
                ))
            else:
                decisions.append(self._hold(
                    request, segment, Status.SUSPENDED,
                    "NO_PAIRED_WITNESS: 缺报窗口内无成对独立见证",
                ))
        return decisions

    @staticmethod
    def _hold(request: ReviewRequest, segment: Interval, status: Status,
              reason: str, profile: Optional[str] = None) -> ReviewDecision:
        return ReviewDecision(
            order_id=request.order_id, point=request.point,
            route=Route.DUAL_WITNESS, status=status, segment=segment,
            reason=reason, profile=profile,
        )


class InspectorReviewer:
    """Route B: confidential inspector proofreads the full validity ledger.

    The customer must expose the entire non-public synthetic ledger.  Shift
    positions are fixed by comparing consecutive ledger periods, and a
    long cert may then cover the later active half.  In a later dispute the
    customer only hands over a scope proof and the registered audit id.
    """

    route = Route.INSPECTOR_LOG

    def __init__(self, store: RecordStore):
        self.store = store

    def review(self, request: ReviewRequest) -> list[ReviewDecision]:
        if not self.store.known_point(request.point):
            return [ReviewDecision(
                order_id=request.order_id, point=request.point,
                route=self.route, status=Status.SUSPENDED,
                segment=request.window,
                reason="UNKNOWN_POINT: 产线标识未由业主目录登记",
            )]

        book = self.store.book_for(request.point)
        if book is None:
            return [ReviewDecision(
                order_id=request.order_id, point=request.point,
                route=self.route, status=Status.DENIED,
                segment=request.window,
                reason="NO_LEDGER: 检查员没有可校对的完整有效期日志",
            )]
        if not book.released:
            return [ReviewDecision(
                order_id=request.order_id, point=request.point,
                route=self.route, status=Status.DENIED,
                segment=request.window,
                reason="LEDGER_NOT_RELEASED: 客户必须让检查员看见整段非公开合成台账",
            )]

        # Compare ledger coverage against the requested window.  A gap is a
        # missing-report segment of its own; covered segments are still
        # decided on their own merits, one ledger period at a time.
        covered = merge_intervals(p.covers for p in book.periods)
        decisions: list[ReviewDecision] = []

        def _gap(segment: Interval, reason: str) -> ReviewDecision:
            return ReviewDecision(
                order_id=request.order_id, point=request.point,
                route=self.route, status=Status.DENIED,
                segment=segment, reason=reason,
            )

        cursor = request.window.start
        for iv in covered:
            hit = iv.intersect(request.window)
            if hit is None:
                continue
            if hit.start > cursor:
                decisions.append(_gap(
                    Interval(cursor, hit.start),
                    "LEDGER_GAP: 台账存在缺报窗口，无法按比对换档位置签证",
                ))
            cursor = max(cursor, hit.end)
        if cursor < request.window.end:
            decisions.append(_gap(
                Interval(cursor, request.window.end),
                "LEDGER_GAP: 台账未覆盖申请窗口末端",
            ))

        for period in book.periods:
            segment = period.covers.intersect(request.window)
            if segment is None:
                continue
            if period.profile == "未启用":
                decisions.append(ReviewDecision(
                    order_id=request.order_id, point=request.point,
                    route=self.route, status=Status.SUSPENDED,
                    segment=segment,
                    reason="NO_ACTIVE_PROFILE: 该换档位置台账记为未启用，不签长证",
                ))
                continue
            prof = self.store.profile_or_none(period.profile)
            if prof is None or request.point not in prof.lines:
                decisions.append(ReviewDecision(
                    order_id=request.order_id, point=request.point,
                    route=self.route, status=Status.DENIED,
                    segment=segment,
                    reason="ORPHAN_LEDGER_PROFILE: 台账配置未登记或不覆盖该线",
                ))
                continue
            cert = LongCert(
                serial=_serial("IL", request.point, segment, period.profile, book.audit_id),
                point=request.point,
                profile=period.profile,
                valid=segment,
                route=self.route,
                audit_id=book.audit_id,
            )
            decisions.append(ReviewDecision(
                order_id=request.order_id, point=request.point,
                route=self.route, status=Status.ISSUED, segment=segment,
                reason="FULL_LEDGER_MATCH: 整段台账校对一致，按比对换档位置签证",
                profile=period.profile, cert=cert,
                range_proof=RangeProof(request.point, segment, book.audit_id),
            ))
        return decisions
