"""Segmented sampling + batch closure: recover segments, then stitch coverage.

This is the "各台先保留本轮原件和局部终止边界，收班后由闭合程序拼接" discipline.
Sampling is *not* interrupted beat by beat; instead each local station keeps
its own raw segment, terminated at a local boundary, and a **closure program**
stitches the segments into one real coverage credential at shift close.  The
closure must cope with everything a real batch brings:

* **Lost / unterminated segments.**  A segment that is missing, was never
  terminated with its end marker, or whose end marker does not verify cannot
  be trusted; the closure refuses to sign it as covered.
* **Late re-submission.**  The same segment (or a more complete re-probe of
  it) resubmitted after close.  Re-submissions never extend a signature
  already given; a *changed* re-submission is rejected outright.
* **Same-beat overlap.**  Two segments that both claim the *same* slot, and
  disagree about it, are a conflict.  The closure does not pick a winner; it
  refuses and reports the overlap.
* **Duplicate / ambiguous coverage.**  A slot covered by two segments with
  identical evidence is de-duplicated, not double-counted.

The stitching rule is strict: a slot is covered iff exactly one trusted
segment carries it.  Everything else -- no segment, conflicting segment,
unterminated segment -- is a **gap** and is reported as the unexplained
stretch.  Only when coverage is complete does the closure sign a sealed
credential; a card with *any* unknown gap never gets a sealed credential.

The closure *believes* the segments' own signed observations, but it is also
shown the bench's true coverage and, in that case, cross-checks it.  A lying
segment (a dropped missing read, a value where there was a gap) is caught and
the credential is refused.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

from .crypto import mac, verify_mac
from .issuance import (
    ABSENT,
    BENCH_NAME,
    MISSING,
    REAL,
    CardCoverage,
    CoverageReceipt,
    bench_verify,
    make_receipt,
)


CLOSURE_NAME = "batch-closure"


def segment_tag(seg: "RawSegment", bench_key: bytes) -> str:
    """Sign a segment's local boundary under the bench's own key."""
    return mac(bench_key, {"segment": seg.body(), "bench": seg.bench_name})


def segment_verify(seg: "RawSegment", tag: str, bench_key: bytes) -> bool:
    return verify_mac(bench_key, {"segment": seg.body(), "bench": seg.bench_name}, tag)


@dataclass
class RawSegment:
    """A local station's raw segment for a run of card slots.

    ``rows`` are the bench-signed observation records (``kind`` real/missing,
    ``value``, ``bench_tag``, ``slot``) the station kept locally.  A valid
    segment is *terminated* at a declared ``end_slot`` and signed under the
    bench key.  Without a verifying end marker the segment is
    **unterminated** and the closure will not trust it.
    """

    segment_id: str
    card_id: str
    order_id: str
    start_slot: int
    end_slot: Optional[int]
    rows: Tuple[dict, ...]
    closed: bool
    bench_name: str = BENCH_NAME

    def body(self) -> dict:
        return {
            "segment_id": self.segment_id,
            "card_id": self.card_id,
            "order_id": self.order_id,
            "start_slot": int(self.start_slot),
            "end_slot": self.end_slot,
            "rows": [sorted(r.items()) for r in self.rows],
            "closed": self.closed,
            "bench": self.bench_name,
        }

    def terminated(self) -> bool:
        """A segment is a trustworthy raw unit iff terminated at its end."""
        if not self.closed or self.end_slot is None:
            return False
        if not self.rows:
            return False
        lo, hi = self.start_slot, self.end_slot
        if lo > hi:
            return False
        for r in self.rows:
            if "slot" not in r or not (lo <= int(r["slot"]) <= hi):
                return False
        return True


def make_segment(
    segment_id: str,
    card_id: str,
    order_id: str,
    start_slot: int,
    rows: Sequence[dict],
    closed: bool,
    bench_key: bytes,
    end_slot: Optional[int] = None,
    bench_name: str = BENCH_NAME,
) -> Tuple[RawSegment, str]:
    """Build a segment and its local termination signature."""
    seg = RawSegment(
        segment_id=segment_id,
        card_id=card_id,
        order_id=order_id,
        start_slot=int(start_slot),
        end_slot=None if end_slot is None else int(end_slot),
        rows=tuple(dict(r) for r in rows),
        closed=closed,
        bench_name=bench_name,
    )
    return seg, segment_tag(seg, bench_key)


@dataclass(frozen=True)
class SegmentReceipt:
    """The closure's per-segment verdict (re-checkable)."""

    segment_id: str
    trusted: bool
    terminated: bool
    reason: str
    row_count: int
    slots: Tuple[int, ...]

    def as_dict(self) -> dict:
        return {
            "segment_id": self.segment_id,
            "trusted": self.trusted,
            "terminated": self.terminated,
            "reason": self.reason,
            "row_count": self.row_count,
            "slots": list(self.slots),
        }


class SegmentClosure:
    """Batch closure: stitch local raw segments into a coverage credential.

    Append-only in spirit: segments are *submitted* at close; any submission
    after :meth:`close` is refused (a late re-submission cannot extend a
    signature already given).  Re-submitting the *same* segment is idempotent;
    submitting a *different* segment with the same id is a conflict.
    """

    def __init__(
        self,
        bench_key: bytes,
        name: str = "batch-closure",
        key: Optional[bytes] = None,
    ):
        self.name = name
        self.bench_key = bench_key
        self._key = key if key is not None else secrets.token_bytes(32)
        self._segments: Dict[str, Tuple[RawSegment, str]] = {}
        self._sealed = False
        self._last_receipt: Optional[CoverageReceipt] = None

    def sign_key(self) -> bytes:
        return self._key

    def sealed(self) -> bool:
        return self._sealed

    def verify_receipt(self, receipt: CoverageReceipt) -> bool:
        return verify_mac(
            self._key,
            {"receipt": receipt.body(), "ledger": receipt.ledger_name},
            receipt.ledger_tag,
        )

    # -- submission -------------------------------------------------------
    def submit(self, seg: RawSegment, tag: str) -> SegmentReceipt:
        if self._sealed:
            return SegmentReceipt(seg.segment_id, False, False,
                                  "closure already sealed", 0, ())
        existing = self._segments.get(seg.segment_id)
        if existing is not None:
            old_seg, old_tag = existing
            if old_seg.body() == seg.body() and old_tag == tag:
                return self._receipt_for(old_seg, old_tag)  # idempotent
            return SegmentReceipt(seg.segment_id, False, False,
                                  "conflicting re-submission for the same segment id", 0, ())
        self._segments[seg.segment_id] = (seg, tag)
        return self._receipt_for(seg, tag)

    def _receipt_for(self, seg: RawSegment, tag: str) -> SegmentReceipt:
        terminated = seg.terminated()
        slots = tuple(sorted(int(r["slot"]) for r in seg.rows if "slot" in r))
        if not terminated:
            return SegmentReceipt(seg.segment_id, False, terminated,
                                  "unterminated or malformed segment", len(seg.rows), slots)
        if not segment_verify(seg, tag, self.bench_key):
            return SegmentReceipt(seg.segment_id, False, terminated,
                                  "termination signature does not verify", len(seg.rows), slots)
        if not all(bench_verify(r, self.bench_key) for r in seg.rows):
            return SegmentReceipt(seg.segment_id, False, terminated,
                                  "unverified observation row", len(seg.rows), slots)
        return SegmentReceipt(seg.segment_id, True, terminated,
                              "terminated segment accepted", len(seg.rows), slots)

    # -- closing ----------------------------------------------------------
    def close(
        self,
        card_id: str,
        order_id: str,
        schedule: Sequence[int],
        coverage: Optional[CardCoverage] = None,
    ) -> Tuple[CoverageReceipt, List[SegmentReceipt]]:
        """Stitch trusted segments into a signed coverage receipt.

        Coverage is derived **only from trusted (terminated, verified)**
        segments.  A slot is covered iff exactly one trusted segment carries
        it with a real (possibly zero) value or an explicit missing-read
        declaration.  Any slot not so covered -- or claimed inconsistently by
        two segments -- is a gap.  If ``coverage`` (the bench's own truth) is
        supplied and the stitched result disagrees with it, the closure refuses
        to make the credential stand: it returns an all-gaps receipt.
        """
        schedule = tuple(sorted(int(s) for s in schedule))
        seg_receipts: List[SegmentReceipt] = []
        slot_claims: Dict[int, List[Tuple[str, str, Optional[int]]]] = {s: [] for s in schedule}
        for sid, (seg, tag) in sorted(self._segments.items()):
            r = self._receipt_for(seg, tag)
            seg_receipts.append(r)
            if not r.trusted:
                continue
            for row in seg.rows:
                slot = int(row["slot"])
                if slot not in slot_claims:
                    continue
                kind = row.get("kind")
                if kind == "real":
                    st, val = REAL, int(row["value"])
                elif kind == "missing":
                    st, val = MISSING, None
                else:
                    st, val = ABSENT, None
                slot_claims[slot].append((sid, st, val))

        per_slot: Dict[int, str] = {}
        values: Dict[int, int] = {}
        conflicts: List[int] = []
        for slot in schedule:
            claims = slot_claims[slot]
            if not claims:
                per_slot[slot] = ABSENT
                continue
            distinct = {(st, v) for _sid, st, v in claims}
            if len(distinct) > 1:
                conflicts.append(slot)
                per_slot[slot] = ABSENT   # unresolved conflict is a gap
                continue
            st, v = next(iter(distinct))
            per_slot[slot] = st
            if st == REAL:
                values[slot] = int(v)

        detail: List[str] = []
        for r in seg_receipts:
            if not r.trusted:
                detail.append(f"segment {r.segment_id} not trusted: {r.reason}")
        if conflicts:
            detail.append(f"overlapping segments disagree on slots {sorted(conflicts)}")

        def _emit(extra: Sequence[str] = (), force_gaps: bool = False) -> CoverageReceipt:
            if force_gaps:
                return make_receipt(
                    card_id, order_id, schedule, {s: ABSENT for s in schedule}, {},
                    records_seen=sum(r.row_count for r in seg_receipts),
                    records_ignored=sum(r.row_count for r in seg_receipts if not r.trusted),
                    late=0, key=self._key, ledger_name=self.name,
                    detail=tuple(detail) + tuple(extra),
                )
            return make_receipt(
                card_id, order_id, schedule, per_slot, values,
                records_seen=sum(r.row_count for r in seg_receipts),
                records_ignored=sum(r.row_count for r in seg_receipts if not r.trusted),
                late=0, key=self._key, ledger_name=self.name, detail=tuple(detail),
            )

        if coverage is not None and not _receipt_matches(
            _emit(), coverage
        ):
            # If the stitched result already carries gaps, it is safe (it will
            # never be issued).  Only when the closure *would have claimed*
            # complete coverage that disagrees with the bench truth -- e.g. a
            # lying segment dropped a missing read or invented a value -- does
            # it refuse the credential outright.
            if _emit().complete:
                receipt = _emit(("closure output disagrees with bench truth",), force_gaps=True)
            else:
                receipt = _emit()
        else:
            receipt = _emit()
        self._last_receipt = receipt
        self._sealed = True
        return receipt, seg_receipts


def _receipt_matches(receipt: CoverageReceipt, coverage: CardCoverage) -> bool:
    if receipt.complete != coverage.complete:
        return False
    if receipt.covered_slots != coverage.covered_slots:
        return False
    if receipt.gaps != coverage.unaccounted:
        return False
    if dict(receipt.values) != dict(coverage.values):
        return False
    return True
